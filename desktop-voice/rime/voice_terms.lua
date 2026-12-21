-- A bounded, local-only keyboard bridge. No polling or network work.
local M = {}
local function root() return rime_api.get_user_data_dir() end
local cached={}
local function lookup(code,source,threshold)
  local f=io.open(root()..source,'r')
  if not f then return end
  local version=f:read('*l')
  local prior=cached[source]
  if version and (not prior or version~=prior.version) and version:match('^# snapshot %x+$') then
    local result={}
    for i=1,4096 do
      local line=f:read('*l')
      if not line then break end
      local word,c,n=line:match('^([^\t]+)\t([a-z]+)\t(%d+)\t')
      if n and tonumber(n)>=threshold and #word<=128 and #c<=96 then
        local group=result[c] or {}
        if not group[word] and #group<6 then
          group[word]=true
          group[#group+1]=word
        end
        result[c]=group
      end
    end
    cached[source]={words=result,version=version}
  end
  f:close()
  local current=cached[source]
  if current and current.version==version then return current.words[code] end
end

-- Personal English / mixed choices have no safe representation in sync v1.
-- Count only selected dictionary candidates. Raw text and keystrokes are excluded.
local function chosen(ctx)
  if ctx:get_option('incognito') then return end
  local cand=ctx:get_selected_candidate()
  if not cand then return end
  local c=cand:get_genuine()
  if c.type~='table' and c.type~='user_table' then return end
  local text,code=ctx:get_commit_text(),ctx.input:lower()
  if text~=cand.text or not text:find('[a-zA-Z]') or #text>80 or #code<2 or #code>64
      or not code:match('^[a-z]+$') or text:find('[%c@/\\]') then return end
  -- Exclude arbitrary expansions of personal shortcuts and pass-through codes.
  if not text:find('[\128-\255]') and text:lower():gsub('[^a-z]','')~=code then return end
  local path=root()..'/voice-local/keyboard.tsv'
  local old=io.open(path,'r')
  local keep,n={},0
  if old then
    for line in old:lines() do
      local w,k,v=line:match('^([^\t]+)\t([a-z]+)\t(%d+)\t%d+$')
      if w==text and k==code then n=tonumber(v)
      elseif w and #keep<511 then keep[#keep+1]=line end
    end
    old:close()
  end
  local f=io.open(path..'.tmp','w')
  if not f then return end
  local ok=f:write(text,'\t',code,'\t',tostring(math.min(n+1,1000000)),'\t',os.time(),'000\n')
  if ok and #keep>0 then ok=f:write(table.concat(keep,'\n'),'\n') end
  if f:close() and ok then os.rename(path..'.tmp',path) else os.remove(path..'.tmp') end
end
function M.init(env)
  env.conn=env.engine.context.commit_notifier:connect(chosen)
end
function M.fini(env) env.conn:disconnect() end
function M.func(input,seg,env)
  if env.engine.context:get_option('incognito') or #input<2 or #input>96 then return end
  local code=input:lower():gsub("[' ]","")
  -- Explicit words come first. A single observed edit is not a keyboard entry.
  local seen,rank={},0
  for _,words in ipairs({lookup(code,'/voice-terms.tsv',1) or {},
                         lookup(code,'/voice-local/edits.tsv',2) or {}}) do
    for _,word in ipairs(words) do
      if not seen[word] then
        seen[word]=true
        rank=rank+1
        local c=Candidate('voice_term',seg.start,seg._end,word,'')
        c.preedit=input
        c.quality=1.85-rank*0.01
        yield(c)
        if rank>=6 then return end
      end
    end
  end
end
return M
