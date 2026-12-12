-- Fault injection uses the production aggregate writer in a temporary directory.
local dir = rime_api.get_user_data_dir()..'/selection-learning/'
local path = dir..'xing.tsv'
local original = '行\txing\t2\t100\n星\txing\t3\t100\n'
local open, rename, config = io.open, os.rename, package.config
local function read(name)
  local file = assert(open(name,'rb'))
  local data = file:read('a')
  assert(file:close())
  return data
end

for _,failure in ipairs({'write','flush','close','rename','none'}) do
  local file = assert(open(path,'wb'))
  assert(file:write(original))
  assert(file:close())
  package.loaded.selection_learning = nil
  local learning = require('selection_learning')
  local renames = 0
  os.rename = function(from,to)
    renames = renames + 1
    if failure=='rename' and to==path and from~=path..'.old' then return nil,'rename failed' end
    return rename(from,to)
  end
  package.config = '\\'..config:sub(2)
  io.open = function(name,mode)
    local f = open(name,mode)
    if not f or not mode:find('w') or name:sub(1,#path)~=path then return f end
    local writes = 0
    return {
      write=function(_, ...)
        writes = writes + 1
        if writes==3 then
          if failure=='write' then return nil,'no space' end
          if failure=='flush' or failure=='close' then return f end
        end
        return f:write(...)
      end,
      flush=function()
        if failure=='flush' then return nil,'no space' end
        return f:flush()
      end,
      close=function()
        local ok = f:close()
        if failure=='close' then return nil,'no space' end
        return ok
      end
    }
  end
  learning.record('xing','行',0)
  io.open, os.rename, package.config = open, rename, config
  if failure~='none' then
    assert(read(path)==original, failure..' replaced last complete file')
    if failure~='rename' then assert(renames==0, 'published failed write') end
    local stats = learning.ranking('xing')
    assert(stats['行'].count==3 and stats['星'].count==3)
    -- Another selection retries the pending snapshot, without counting it again.
    learning.record('zi','字',0)
  end
  package.loaded.selection_learning = nil
  local stats = require('selection_learning').ranking('xing')
  assert(stats['行'].count==3 and stats['星'].count==3, failure..' lost a selection')
end

-- Existing recovery files can outlive a failed Windows rename. Ignore a bad
-- copy as a whole, retain the highest complete counts and ignore staging.
local function write(name, data)
  local file=assert(open(name,'wb'))
  assert(file:write(data))
  assert(file:close())
end
write(path,original)
write(path..'.new','行\txing\t99\t150\n星\txing\t')
write(path..'.old','行\txing\t4\t99\n')
write(path..'.tmp','行\txing\t20\t250\n')
package.loaded.selection_learning=nil
local learning=require('selection_learning')
local stats=learning.ranking('xing')
assert(stats['行'].count==4 and stats['行'].last==100 and stats['星'].count==3)
learning.record('xing','行',0)
assert(read(path):find('行\txing\t5\t',1,true))

-- A wholly damaged reading stays untouched and can recover on a later selection.
write(dir..'yi.tsv','一\tyi\t2\t')
learning.record('yi','一',0)
assert(read(dir..'yi.tsv')=='一\tyi\t2\t')
write(dir..'yi.tsv','一\tyi\t2\t120\n')
learning.record('yi','一',0)
assert(read(dir..'yi.tsv'):find('一\tyi\t3\t',1,true))
