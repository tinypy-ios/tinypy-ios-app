-- RimeInput 共享英文释义提示过滤器（跨 Windows 小狼毫 / Android Fcitx5-Rime / macOS / iOS / Linux）
-- 依赖 rime_ice 的 translator/spelling_hints + translator/keep_comments: true。
-- 挂载位置：紧跟在 corrector.lua 之后。
--
-- 设计原则（对齐原 TinyPY 习惯并结合 RIME 2.0 精确读音）：
-- 1. 仅在开启 `english_hints` 开关时才按需加载词表，关闭时零内存占用且清空原始拼音注释；
-- 2. 分层显示：多字词（>=2字）由 librime 精确词典读音直接查表（支持简拼/半拼，不再中途闪烁消失）；
--    单字默认仍须完整拼音（`strict_single_char_full_pinyin: true`），避免单字母起手闪烁与多音字歧义；
-- 3. 保留 corrector.lua 产出的错音/错字提示（含声调或汉字，不匹配纯 ASCII 拼音）；
-- 4. 支持 `english_show_pos` 开关控制是否显示词性（n. / v. / adj. 等）；
-- 5. 保留「一朵/一束 + 花 -> flower」强搭配消歧规则。

--
-- 低内存模式（iOS 键盘扩展等内存受限环境）：若数据目录下存在 english_gloss.bkt（由
-- tools/build_gloss_buckets.py 从 english_gloss.tsv 生成的分桶文件），则只把 4,097 个桶偏移读进内存，
-- 每次查词按键哈希定位一个约 2 KB 的桶从磁盘读取，并保留一个小的近期结果缓存；
-- 找不到 .bkt 时退回原来的整表加载方式，行为与原版完全一致。

local M = {}

local function normalize_event_code(code)
    return (code or ""):lower():gsub("[^a-z]", "")
end

local function compact_event_log(path, kind, code, word, hits)
    local baseline_path = path:gsub("%.tinypy%-blacklist%-events%.tsv$",
        ".tinypy-blacklist-baseline.tsv")
    local baseline = {}
    local baseline_fh = io.open(baseline_path, "rb")
    if baseline_fh then
        for line in baseline_fh:lines() do
            local bcode, bword, bhits = line:match("^([^\t]+)\t([^\t]+)\t?(%d*)$")
            if bcode and bword then
                bcode = normalize_event_code(bcode)
                if bcode ~= "" then
                    local key = bcode .. "\t" .. bword
                    local count = tonumber(bhits) or 0
                    baseline[key] = count > 0 and (key .. "\t" .. count) or key
                end
            end
        end
        baseline_fh:close()
    end

    local latest = {}
    local order = 0
    local fh = io.open(path, "rb")
    if fh then
        for line in fh:lines() do
            local stamp, op, ecode, eword, ehits = line:match(
                "^(%d+)\t([DR])\t([^\t]+)\t([^\t]+)\t(%d+)$")
            if stamp and ecode and eword then
                order = order + 1
                local ekey = normalize_event_code(ecode) .. "\t" .. eword
                local count = tonumber(ehits) or 0
                latest[ekey] = {
                    timestamp = tonumber(stamp), order = order, operation = op,
                    row = op == "D" and (count > 0 and (ekey .. "\t" .. count) or ekey),
                }
            end
        end
        fh:close()
    end

    order = order + 1
    local key = normalize_event_code(code) .. "\t" .. word
    local count = tonumber(hits) or 0
    latest[key] = {
        timestamp = os.time(), order = order, operation = kind,
        row = kind == "D" and (count > 0 and (key .. "\t" .. count) or key),
    }

    local retained = {}
    for ekey, entry in pairs(latest) do
        local reflected = entry.operation == "D" and baseline[ekey] == entry.row
            or entry.operation == "R" and baseline[ekey] == nil
        if not reflected then
            table.insert(retained, {key = ekey, entry = entry})
        end
    end
    table.sort(retained, function(a, b)
        if a.entry.timestamp ~= b.entry.timestamp then
            return a.entry.timestamp < b.entry.timestamp
        end
        return a.entry.order < b.entry.order
    end)
    if #retained == 0 then
        os.remove(path)
        return
    end
    fh = io.open(path, "wb")
    if not fh then return end
    for _, item in ipairs(retained) do
        local ecode, eword = item.key:match("^([^\t]+)\t(.+)$")
        local ehits = item.entry.row and item.entry.row:match("\t(%d+)$") or "0"
        fh:write(item.entry.timestamp .. "\t" .. item.entry.operation .. "\t" .. ecode
            .. "\t" .. eword .. "\t" .. ehits .. "\n")
    end
    fh:flush()
    fh:close()
end

local function append_migration_event(kind, code, word, hits)
    if not (rime_api and rime_api.get_user_data_dir) then return end
    local ok, path = pcall(rime_api.get_user_data_dir)
    if not ok or type(path) ~= "string" or path == "" then return end
    path = path .. "/deleted_phrases.tsv"
    path = path:gsub("deleted_phrases%.tsv$", ".tinypy-blacklist-events.tsv")
    compact_event_log(path, kind, code, word, hits)
end

local HOT_MAX = 1024

local cache = {
    loaded = false,
    path = nil,
    with_pos = {},
    plain = {},
    -- 分桶（低内存）模式
    bucketed = false,
    buckets = 0,
    offsets = nil,
    fh = nil,
    hot = {},
    hot_n = 0,
}

local function utf8_char_count(s)
    local n = 0
    local i = 1
    local len = #s
    while i <= len do
        local b = string.byte(s, i)
        if b < 0x80 then
            i = i + 1
        elseif b < 0xE0 then
            i = i + 2
        elseif b < 0xF0 then
            i = i + 3
        else
            i = i + 4
        end
        n = n + 1
    end
    return n
end

local function normalize_reading(raw, delimiter)
    if not raw or raw == "" then return nil end
    local s = raw
    if delimiter and delimiter ~= "" and delimiter ~= " " then
        s = s:gsub(delimiter, " ")
    end
    s = s:gsub("'", " "):gsub("%s+", " "):gsub("^%s+", ""):gsub("%s+$", "")
    if s == "" or not s:match("^[a-z ]+$") then
        return nil
    end
    return s
end

local function resolve_data_path(env)
    local sep = "/"
    if rime_api and rime_api.get_distribution_code_name then
        local ok, dist = pcall(rime_api.get_distribution_code_name)
        if ok and type(dist) == "string" and dist:lower():match("weasel") then
            sep = "\\"
        end
    end
    local candidates = {}
    if env and env.data_path and env.data_path ~= "" then
        table.insert(candidates, env.data_path)
    end
    if rime_api and rime_api.get_user_data_dir then
        local ok, dir = pcall(rime_api.get_user_data_dir)
        if ok and type(dir) == "string" and dir ~= "" then
            local p = (dir .. "/data/english_gloss.tsv"):gsub("/", sep)
            table.insert(candidates, p)
        end
    end
    if rime_api and rime_api.get_shared_data_dir then
        local ok, dir = pcall(rime_api.get_shared_data_dir)
        if ok and type(dir) == "string" and dir ~= "" then
            local p = (dir .. "/data/english_gloss.tsv"):gsub("/", sep)
            table.insert(candidates, p)
        end
    end
    for _, p in ipairs(candidates) do
        local f = io.open(p, "r")
        if f then
            f:close()
            return p
        end
    end
    return nil
end

-- ---------- 分桶（低内存）模式 ----------

local function bkt_path_for(tsv_path)
    if not tsv_path or tsv_path == "" then return nil end
    local p = tsv_path:gsub("%.tsv$", ".bkt")
    if p == tsv_path then p = tsv_path .. ".bkt" end
    return p
end

local function resolve_bucket_path(env)
    local sep = "/"
    if rime_api and rime_api.get_distribution_code_name then
        local ok, dist = pcall(rime_api.get_distribution_code_name)
        if ok and type(dist) == "string" and dist:lower():match("weasel") then
            sep = "\\"
        end
    end
    local candidates = {}
    if env and env.bucket_path and env.bucket_path ~= "" then
        table.insert(candidates, env.bucket_path)
    end
    if env and env.data_path and env.data_path ~= "" then
        table.insert(candidates, bkt_path_for(env.data_path))
    end
    for _, getter in ipairs({ "get_user_data_dir", "get_shared_data_dir" }) do
        if rime_api and rime_api[getter] then
            local ok, dir = pcall(rime_api[getter])
            if ok and type(dir) == "string" and dir ~= "" then
                local p = (dir .. "/data/english_gloss.bkt"):gsub("/", sep)
                table.insert(candidates, p)
            end
        end
    end
    for _, p in ipairs(candidates) do
        local f = io.open(p, "rb")
        if f then
            f:close()
            return p
        end
    end
    return nil
end

local function bucket_of(k, buckets)
    local h = 0
    for i = 1, #k do
        h = (h * 31 + string.byte(k, i)) % 65521
    end
    return h % buckets
end

local function close_buckets()
    if cache.fh then
        pcall(function() cache.fh:close() end)
    end
    cache.fh = nil
end

local function open_buckets(path)
    local fh = io.open(path, "rb")
    if not fh then return false end
    local header = fh:read("*l")
    local n = header and header:match("^# RimeInput%-English%-bkt%-v1 (%d+)$")
    n = n and tonumber(n)
    if not n or n < 1 then
        fh:close()
        return false
    end
    local index = fh:read((n + 1) * 11)
    if not index or #index ~= (n + 1) * 11 then
        fh:close()
        return false
    end
    local offsets = {}
    local i = 0
    for num in index:gmatch("(%d+)\n") do
        i = i + 1
        offsets[i] = tonumber(num)
    end
    if i ~= n + 1 then
        fh:close()
        return false
    end
    cache.fh = fh
    cache.offsets = offsets
    cache.buckets = n
    cache.bucketed = true
    cache.hot = {}
    cache.hot_n = 0
    cache.path = path
    cache.loaded = true
    return true
end

-- 返回 with_pos, plain（均可能为 nil）
local function bucket_lookup(k)
    local hit = cache.hot[k]
    if hit ~= nil then
        if hit == false then return nil, nil end
        return hit[1], hit[2]
    end
    local wp, pl
    local b = bucket_of(k, cache.buckets)
    local s, e = cache.offsets[b + 1], cache.offsets[b + 2]
    if s and e and e > s then
        local blk
        local ok = pcall(function()
            if not cache.fh then
                cache.fh = io.open(cache.path, "rb")
            end
            cache.fh:seek("set", s)
            blk = cache.fh:read(e - s)
        end)
        if not ok then
            close_buckets()
            blk = nil
        end
        if blk then
            local _, j = blk:find("\n" .. k .. "\t", 1, true)
            if j then
                local eol = blk:find("\n", j + 1, true) or (#blk + 1)
                local tab = blk:find("\t", j + 1, true)
                if tab and tab < eol then
                    wp = blk:sub(j + 1, tab - 1)
                    pl = blk:sub(tab + 1, eol - 1)
                    if wp == "" then wp = nil end
                    if pl == "" then pl = nil end
                end
            end
        end
    end
    if cache.hot_n >= HOT_MAX then
        cache.hot = {}
        cache.hot_n = 0
    end
    cache.hot[k] = (wp or pl) and { wp or false, pl or false } or false
    cache.hot_n = cache.hot_n + 1
    return wp, pl
end

-- 统一查词入口：语义与原版 `show_pos and with_pos[k] or plain[k]` 相同
local function gloss_for(k, show_pos)
    if cache.bucketed then
        local wp, pl = bucket_lookup(k)
        return (show_pos and wp) or pl or nil
    end
    return show_pos and cache.with_pos[k] or cache.plain[k]
end

local function ensure_loaded(env)
    if cache.loaded then return true end
    local bpath = resolve_bucket_path(env)
    if bpath and open_buckets(bpath) then
        return true
    end
    local path = resolve_data_path(env)
    if not path then return false end
    local fh = io.open(path, "r")
    if not fh then return false end

    local header = fh:read("*l")
    if not header or not header:match("^# RimeInput%-English%-v1") then
        fh:close()
        return false
    end

    local with_pos = {}
    local plain = {}
    for line in fh:lines() do
        line = line:gsub("\r$", "")
        if line ~= "" and line:sub(1, 1) ~= "#" then
            local w, r, wp, pl = line:match("^([^\t]+)\t([^\t]+)\t([^\t]*)\t([^\t]*)$")
            if w and r then
                local k = w .. "\t" .. r
                if wp and wp ~= "" then with_pos[k] = wp end
                if pl and pl ~= "" then plain[k] = pl end
            end
        end
    end
    fh:close()

    cache.with_pos = with_pos
    cache.plain = plain
    cache.path = path
    cache.loaded = true
    return true
end

local function count_syllables(reading)
    local n = 0
    for _ in reading:gmatch("[a-z]+") do
        n = n + 1
    end
    return n
end

local function extract_compact_preedit(cand, ctx)
    local pre = cand.preedit
    if (not pre or pre == "") and ctx and ctx.input and cand.start and cand._end then
        pre = ctx.input:sub(cand.start + 1, cand._end)
    end
    if not pre or pre == "" then return "" end
    return pre:lower():gsub("[%s']", "")
end

local function matches_full_preedit(cand, reading, ctx)
    local compact_pre = extract_compact_preedit(cand, ctx)
    if compact_pre == "" then return false end
    local compact_read = reading:gsub(" ", "")
    return compact_pre == compact_read
end

local function apply_context_disambiguation(word, reading, gloss, show_pos, committed_text)
    if word == "花" and reading == "hua" and committed_text and committed_text ~= "" then
        if committed_text:sub(-3) == "朵" or committed_text:sub(-3) == "束" then
            return show_pos and "n. flower" or "flower"
        end
    end
    return gloss
end

local function compact_gloss(gloss, max_len)
    if not gloss or gloss == "" or not max_len or max_len <= 0 or #gloss <= max_len then
        return gloss
    end
    local cleaned_parts = {}
    for part in (gloss .. " / "):gmatch("(.-) / ") do
        local p = part:gsub("%s*%b()", ""):gsub("%s+", " ")
            :gsub("^%s+", ""):gsub("%s+$", "")
        if p ~= "" and not p:match("^[a-z]+%.$") then
            table.insert(cleaned_parts, p)
        end
    end
    local s = (#cleaned_parts > 0) and table.concat(cleaned_parts, " / ") or gloss
    if #s <= max_len then
        return s
    end
    if #cleaned_parts > 1 and #cleaned_parts[1] <= max_len then
        return cleaned_parts[1]
    end
    local limit = max_len - 1
    local end_pos = 0
    local pos = 1
    while pos <= #s do
        local b = string.byte(s, pos)
        local width = 1
        if b >= 0xF0 then
            width = 4
        elseif b >= 0xE0 then
            width = 3
        elseif b >= 0xC0 then
            width = 2
        end
        if pos + width - 1 > limit then break end
        end_pos = pos + width - 1
        pos = pos + width
    end
    local cut = s:sub(1, end_pos)
    local space_pos = cut:match("^.*()%s")
    if space_pos and space_pos >= math.floor(max_len * 0.5) then
        cut = cut:sub(1, space_pos - 1)
    end
    cut = cut:gsub("[%s/,;:]+$", "")
    return cut .. "…"
end

local function compact_mobile_gloss(raw)
    if not raw or raw == "" then return raw end
    local parts = {}
    for part in (raw .. " / "):gmatch("(.-) / ") do
        local p = part:gsub("\194\160", " "):gsub("%s*%([^)]*%)", ""):gsub("%s+", " ")
            :gsub("^%s+", ""):gsub("%s+$", "")
        if p ~= "" and not p:match("^[a-z]+%.$") then
            table.insert(parts, p)
        end
    end
    if #parts == 0 then return raw end
    if #parts >= 2 then
        local dual = parts[1] .. " / " .. parts[2]
        if utf8_char_count(dual) <= 14 then return dual end
    end
    return parts[1]
end

local function format_gloss(gloss, max_len)
    return compact_mobile_gloss(compact_gloss(gloss, max_len))
end

function M.init(env)
    local config = env.engine and env.engine.schema and env.engine.schema.config
    env.delimiter = " "
    env.strict_full_pinyin = false
    env.strict_single_char_full_pinyin = true
    env.max_len = 36
    env.data_path = nil
    if config then
        local d = config:get_string("speller/delimiter")
        if d and #d > 0 and d:sub(1, 1) ~= " " then
            env.delimiter = d:sub(1, 1)
        end
        local strict = config:get_bool("english_hints/strict_full_pinyin")
        if strict ~= nil then
            env.strict_full_pinyin = strict
        end
        local strict_single = config:get_bool("english_hints/strict_single_char_full_pinyin")
        if strict_single ~= nil then
            env.strict_single_char_full_pinyin = strict_single
        end
        local ml = config:get_int("english_hints/max_len")
        if ml and ml > 0 then
            env.max_len = ml
        end
        local custom_path = config:get_string("english_hints/data_path")
        if custom_path and custom_path ~= "" then
            env.data_path = custom_path
        end
    end
end

local function read_android_override()
    if not (rime_api and rime_api.get_user_data_dir) then
        return nil
    end
    local ok, dir = pcall(rime_api.get_user_data_dir)
    if not ok or type(dir) ~= "string" or dir == "" then
        return nil
    end
    local fh = io.open(dir .. "/english_hints_override.txt", "r")
    if not fh then
        return nil
    end
    local content = fh:read("*l")
    local hints = nil
    local pos = nil
    if content then
        content = content:gsub("%s+", "")
        if content == "1" then hints = true end
        if content == "0" then hints = false end
        local key, value = content:match("^([%w_]+)=([01])$")
        if key == "hints" then hints = value == "1" end
        if key == "pos" then pos = value == "1" end
    end
    for line in fh:lines() do
        local key, value = line:match("^([%w_]+)%s*=%s*([01])%s*$")
        if key == "hints" then hints = value == "1" end
        if key == "pos" then pos = value == "1" end
    end
    fh:close()
    return hints, pos
end

local function apply_restore_requests()
    if not (rime_api and rime_api.get_user_data_dir) then return end
    local ok, dir = pcall(rime_api.get_user_data_dir)
    if not ok or type(dir) ~= "string" or dir == "" then return end
    local path = dir .. "/deleted_phrases.restore"
    local claimed = path .. ".claimed"
    local claimed_fh = io.open(claimed, "r")
    if not claimed_fh then
        local renamed = os.rename(path, claimed)
        if not renamed then return end
        claimed_fh = io.open(claimed, "r")
    end
    if not claimed_fh then return end
    local requests = {}
    for line in claimed_fh:lines() do
        local code, word = line:match("^([^%s\t]+)\t([^\t]+)$")
        if code and word then requests[#requests + 1] = { code, word } end
    end
    claimed_fh:close()
    if #requests == 0 then
        os.remove(claimed)
        return
    end
    local loaded, store = pcall(require, "phrase_blacklist_store")
    if not loaded or not store then return end
    store.load(nil, true)
    local failed = {}
    for _, request in ipairs(requests) do
        if store.is_deleted(request[1], request[2]) then
            if store.remove(request[1], request[2]) then
                append_migration_event("R", request[1], request[2], 0)
            else
                failed[#failed + 1] = request
            end
        end
    end
    if #failed == 0 then
        os.remove(claimed)
        return
    end

    local tmp = claimed .. ".tmp"
    local out = io.open(tmp, "wb")
    if not out then return end
    out:write("# RimeInput-RestoreRequests-v1\n")
    for _, request in ipairs(failed) do
        out:write(request[1] .. "\t" .. request[2] .. "\n")
    end
    out:flush()
    out:close()
    local renamed = os.rename(tmp, claimed)
    if not renamed then
        os.remove(claimed)
        os.rename(tmp, claimed)
    end
end

function M.func(input, env)
    apply_restore_requests()
    local ctx = env.engine and env.engine.context
    local override, pos_override = read_android_override()
    local enabled
    if override ~= nil then
        enabled = override
    else
        enabled = not (ctx and ctx:get_option("hide_english_hints"))
    end
    local show_pos = pos_override
    if show_pos == nil then
        show_pos = not (ctx and ctx:get_option("hide_english_pos"))
    end
    local committed = ""
    if enabled and ctx and ctx.get_commit_text then
        local ok, txt = pcall(function() return ctx:get_commit_text() end)
        if ok and type(txt) == "string" then
            committed = txt
        end
    end
    if enabled then
        ensure_loaded(env)
    end

    for cand in input:iter() do
        local comment = cand.comment or ""
        local reading = normalize_reading(comment, env.delimiter)
        if reading then
            local genuine = cand.get_genuine and cand:get_genuine() or cand
            local new_comment = ""
            if enabled and cache.loaded then
                local text = cand.text or ""
                local char_count = utf8_char_count(text)
                if char_count == count_syllables(reading) then
                    local need_full = env.strict_full_pinyin or (env.strict_single_char_full_pinyin and char_count == 1)
                    local allow = false
                    if need_full then
                        allow = matches_full_preedit(cand, reading, ctx)
                    else
                        -- Multi-char word: require at least 2 input letters so a single starting keystroke never flashes glosses.
                        local compact_pre = extract_compact_preedit(cand, ctx)
                        allow = (#compact_pre >= 2)
                    end
                    if allow then
                        local k = text .. "\t" .. reading
                        local g = gloss_for(k, show_pos)
                        if g and g ~= "" then
                            g = apply_context_disambiguation(text, reading, g, show_pos, committed)
                            new_comment = format_gloss(g, env.max_len)
                        end
                    end
                end
            end
            genuine.comment = new_comment
        end
        yield(cand)
    end
end

-- Helper exposed for offline unit testing
M._cache = cache
M._normalize_reading = normalize_reading
M._read_runtime_override = read_android_override
M._apply_restore_requests = apply_restore_requests
M._utf8_char_count = utf8_char_count
M._ensure_loaded = ensure_loaded
M._gloss_for = gloss_for
M._compact_gloss = compact_gloss
M._format_gloss = format_gloss
M._bucket_of = bucket_of

function M.fini(env)
    -- 释放文件句柄；下次使用时按需重新打开
    close_buckets()
end

return M
