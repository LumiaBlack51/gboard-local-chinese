-- Aggregate actual selections only. No per-keystroke history or network work.
local M = {}
local snapshots = require('phrase_lookup')
local local_codes = {}
local local_order = {}
local pending, retry_order = {}, {}

function M.compact(code)
  return (code:gsub('u:','v'):gsub('ü','v'):gsub("[' ’]",''))
end

local function valid_word(word)
  local size = utf8.len(word)
  if not size or size < 1 or size > 32 then return false end
  for _, c in utf8.codes(word) do
    if not (c==0x3007 or (c>=0x3400 and c<=0x9fff) or (c>=0xf900 and c<=0xfaff)
      or (c>=0x20000 and c<=0x323af)) then return false end
  end
  return true
end

local function root() return rime_api.get_user_data_dir() end
local function merge(rows,word,count,last)
  local previous=rows[word] or {count=0,last=0}
  rows[word]={count=math.max(previous.count,count),last=math.max(previous.last,last)}
end

local function read_rows(file,expected)
  local rows={}
  for line in file:lines() do
    if line~='' and line:sub(1,1)~='#' then
      local word,code,count,last=line:match('^([^\t]+)\t([a-z]+)\t(%d+)\t(%d+)\r?$')
      if code~=expected or #count>7 or #last>16 or not valid_word(word) then return nil end
      count,last=tonumber(count),tonumber(last)
      if count<1 or count>1000000 or last>9000000000000000 then return nil end
      merge(rows,word,count,last)
    end
  end
  return rows
end

local function local_group(code,retry)
  local path=root()..'/selection-learning/'..code..'.tsv'
  if pending[path] then return pending[path].group,path end
  if local_codes[path]==nil or (retry and local_codes[path]==false) then
    -- Match the sync reader: never use a prefix from a broken recovery file
    -- as the baseline for the next selection.
    local own,found={},false
    for _,suffix in ipairs({'','.new','.old'}) do
      local file=io.open(path..suffix,'r')
      if file then
        found=true
        local ok,rows=pcall(read_rows,file,code)
        file:close()
        if ok and rows then
          for word,row in pairs(rows) do merge(own,word,row.count,row.last) end
        end
      end
    end
    if local_codes[path]==nil then
      local_order[#local_order+1]=path
      if #local_order>128 then local_codes[table.remove(local_order,1)]=nil end
    end
    -- Cache failure until the next selection, rather than rereading every key.
    if found and not next(own) then own=false end
    local_codes[path]=own
  end
  if not local_codes[path] then return {},nil end
  return local_codes[path],path
end

local function group(name,code)
  local rows=snapshots.iter(name,code)
  local result={}
  if not rows then return result end
  for word,stats in rows do
    local count,last=stats:match('^(%d+)\t(%d+)$')
    if count and valid_word(word) then
      count,last=tonumber(count),tonumber(last)
      if count>0 and count<=1000000 then result[word]={count=count,last=last} end
    end
  end
  return result
end

local function shared(code) return group('cloud-learning.tsv',code) end
local function historical(code) return group('local-native-learning.tsv',code) end

function M.ranking(raw)
  local code=M.compact(raw)
  if #code>128 or not code:match('^[a-z]+$') then return {},nil end
  local own=local_group(code)
  local merged,latest_remote,latest_local,preferred={},0,0,nil
  for word,row in pairs(shared(code)) do
    merged[word]={count=row.count,last=row.last}
    latest_remote=math.max(latest_remote,row.last)
  end
  for word,row in pairs(own) do
    merge(merged,word,row.count,row.last)
    if row.last>latest_local then latest_local,preferred=row.last,word end
  end
  -- Older remote totals cannot pin a word above a newer explicit local choice.
  if latest_local==0 or latest_local<latest_remote then preferred=nil end
  return merged,preferred
end

local function publish(temporary,path)
  if os.rename(temporary,path) then return true end
  -- Windows CRT rename does not replace an existing destination. Never
  -- remove the recovery copy when the main file is already missing.
  if package.config:sub(1,1)~='\\' then return false end
  local current=io.open(path,'r')
  if not current then return false end
  current:close()
  local backup=path..'.old'
  os.remove(backup)
  if not os.rename(path,backup) then return false end
  if os.rename(temporary,path) then
    os.remove(backup)
    return true
  end
  os.rename(backup,path)
  return false
end

local function save(path,code,group)
  -- A failed write may leave a valid prefix. Both readers ignore .tmp.
  local temporary=path..'.tmp'
  local file=io.open(temporary,'w')
  if not file then return false end
  local words={};for text in pairs(group) do words[#words+1]=text end;table.sort(words)
  local ok=file:write('# Local selection aggregates:1\n')
  for _,text in ipairs(words) do
    if not ok then break end
    local row=group[text]
    ok=file:write(text,'\t',code,'\t',string.format('%.0f',row.count),'\t',string.format('%.0f',row.last),'\n')
  end
  ok=ok and file:flush()
  local closed=file:close()
  if ok and closed and publish(temporary,path) then return true end
  os.remove(temporary)
  return false
end

function M.record(raw,word,native_count)
  local code=M.compact(raw)
  if #code>128 or not code:match('^[a-z]+$') or not valid_word(word) then return end
  local group,path=local_group(code,true)
  if not path then return end -- Preserve unreadable originals for recovery.
  local previous=group[word] or {count=0,last=0}
  local baseline=historical(code)[word]
  local latest=0
  for _,row in pairs(group) do latest=math.max(latest,row.last) end
  for _,row in pairs(shared(code)) do latest=math.max(latest,row.last) end
  local now=os.time()*1000
  group[word]={count=math.min(1000000,math.max(previous.count+1,(native_count or 0)+1,(baseline and baseline.count or 0)+1)),
    last=math.max(now,math.min(now+300000,latest+1))}
  if not save(path,code,group) then
    if not pending[path] then
      pending[path]={code=code,group=group}
      retry_order[#retry_order+1]=path
    end
    return
  end
  -- Coalesce by reading and retry at most one other dirty aggregate per
  -- successful selection. Neither a lookup nor a retry increments a count.
  pending[path]=nil
  if #retry_order==0 then return end
  local other=table.remove(retry_order,1)
  local entry=pending[other]
  if entry then
    if save(other,entry.code,entry.group) then pending[other]=nil
    else retry_order[#retry_order+1]=other end
  end
end

function M.committed(ctx)
  if ctx:get_option('incognito') then return end
  local word=ctx:get_commit_text()
  local candidate=ctx:get_selected_candidate()
  local native_count=0
  if candidate and candidate.text==word then
    local ok,count=pcall(function() return candidate:get_genuine().entry.commit_count end)
    if ok and count then native_count=math.max(0,count) end
  end
  M.record(ctx.input,word,native_count)
end

return M
