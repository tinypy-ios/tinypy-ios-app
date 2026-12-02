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
--
-- 个人覆盖表 user_english_gloss.tsv（与 TinyPY 2.1.4 相同，见下方「个人覆盖表」一节）：
-- 放在用户 RIME 目录，升级不覆盖；先查它再查内置词表，释义填 "-" 可隐藏该词释义。
--
-- 与 locale 无关：Lua 的 %s/%a/%w/%l/%u/%p 和 string.lower 跟随 C 库 locale。macOS 的 UTF-8
-- locale 把字节 0x85、0xA0 当空白，而它们出现在汉字的 UTF-8 编码里（包 = E5 8C 85），所以本文件
-- 只用显式 ASCII 字符集；在 "C" locale 下结果与原写法逐字节相同。

local M = {}

local HOT_MAX = 1024

-- ASCII 空白，等于 "C" locale 的 %s
local WS = "[ \t\r\n\f\v]+"
local LEAD_WS = "^[ \t\r\n\f\v]+"
local TRAIL_WS = "[ \t\r\n\f\v]+$"

local ASCII_LOWER = {}
for byte = 65, 90 do
    ASCII_LOWER[string.char(byte)] = string.char(byte + 32)
end

-- 只把 A-Z 变小写，等于 "C" locale 的 string.lower
local function ascii_lower(s)
    return (s:gsub("[A-Z]", ASCII_LOWER))
end

local function trim(s)
    return (s:gsub(LEAD_WS, ""):gsub(TRAIL_WS, ""))
end

local function path_sep()
    if rime_api and rime_api.get_distribution_code_name then
        local ok, dist = pcall(rime_api.get_distribution_code_name)
        if ok and type(dist) == "string" and ascii_lower(dist):match("weasel") then
            return "\\"
        end
    end
    return "/"
end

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
    s = s:gsub("'", " "):gsub(WS, " "):gsub(LEAD_WS, ""):gsub(TRAIL_WS, "")
    if s == "" or not s:match("^[a-z ]+$") then
        return nil
    end
    return s
end

local function resolve_data_path(env)
    local sep = path_sep()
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
    local sep = path_sep()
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
    local n = header and header:match("^# RimeInput%-English%-bkt%-v1 ([0-9]+)$")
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
    for num in index:gmatch("([0-9]+)\n") do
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
        return hit[1] or nil, hit[2] or nil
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

-- ---------- 个人覆盖表 user_english_gloss.tsv ----------
-- 与 TinyPY 2.1.4 english_hints.lua 的 load_user_overrides / lookup_zh / lookup_en 相同：
-- 先找用户 RIME 目录，再找共享目录。UTF-8，每行三列，用 Tab 分隔：
--   词<TAB>读音或 *<TAB>释义      汉→英；读音按音节用空格分开（ping guo），* 表示所有读音
--   en<TAB>英文词<TAB>中文释义     英→汉；先按原样查，再按小写查
-- 释义为 "-"、"NONE" 或空即隐藏该词释义；空行、# 开头的行和列数不是 3 的行忽略；同一个词后写的行优先。
-- 显示时与内置释义同样处理：关闭词性时去掉 "n. " 等前缀，过长时按同一规则缩短。
-- 2.1.4 只在加载词表时读一次。iOS 键盘进程常驻，而 TinyPY App 随时会改这个文件，所以打字时
-- 最多每秒读一次文件，内容变了才重新解析；表只有用户自己写的几行，内存可忽略。

local USER_GLOSS_FILE = "user_english_gloss.tsv"

local user = {
    zh = nil,      -- ["词|ping_guo"] 或 ["词|*"] = 释义
    en = nil,      -- ["Word"] 和 ["word"] = 释义
    raw = nil,     -- 上次读到的文件内容；false 表示没有文件
    checked = nil, -- 上次检查时的 os.time()
}

local function parse_user_gloss(text)
    local zh, en, any = {}, {}, false
    for line in text:gmatch("[^\n]+") do
        line = line:gsub("\r$", "")
        if line ~= "" and line:sub(1, 1) ~= "#" then
            local c1, c2, c3 = line:match("^([^\t]+)\t([^\t]+)\t([^\t]*)$")
            if c1 and c2 then
                c1, c2, c3 = trim(c1), trim(c2), trim(c3 or "")
                if ascii_lower(c1) == "en" and c2 ~= "" then
                    en[c2] = c3
                    en[ascii_lower(c2)] = c3
                    any = true
                elseif c1 ~= "" and c2 ~= "" then
                    local rk = (c2 == "*") and "*" or (ascii_lower(c2):gsub(WS, "_"))
                    zh[c1 .. "|" .. rk] = c3
                    any = true
                end
            end
        end
    end
    if any then return zh, en end
    return nil, nil
end

local function read_user_gloss_file()
    local sep = path_sep()
    for _, getter in ipairs({ "get_user_data_dir", "get_shared_data_dir" }) do
        if rime_api and rime_api[getter] then
            local ok, dir = pcall(rime_api[getter])
            if ok and type(dir) == "string" and dir ~= "" then
                local fh = io.open((dir .. "/" .. USER_GLOSS_FILE):gsub("/", sep), "rb")
                if fh then
                    local text = fh:read("*a")
                    fh:close()
                    return text or ""
                end
            end
        end
    end
    return false
end

local function refresh_user_gloss(force)
    local now = os.time()
    if not force and user.checked == now then return end
    user.checked = now
    local text = read_user_gloss_file()
    if text == user.raw then return end
    user.raw = text
    if text then
        user.zh, user.en = parse_user_gloss(text)
    else
        user.zh, user.en = nil, nil
    end
end

local function clear_user_gloss()
    user.zh, user.en, user.raw, user.checked = nil, nil, nil, nil
end

-- 返回 释义, 是否命中个人表；命中但设为隐藏时释义为 nil
local function user_gloss_zh(word, reading)
    local t = user.zh
    if not t then return nil, false end
    local ov = t[word .. "|" .. (reading:gsub(" ", "_"))]
    if ov == nil then ov = t[word .. "|*"] end
    if ov == nil then return nil, false end
    if ov == "" or ov == "-" or ov == "NONE" then return nil, true end
    return ov, true
end

local function user_gloss_en(word)
    local t = user.en
    if not t then return nil, false end
    local ov = t[word]
    if ov == nil then ov = t[ascii_lower(word)] end
    if ov == nil then return nil, false end
    if ov == "" or ov == "-" or ov == "NONE" then return nil, true end
    return ov, true
end

-- 个人释义只有一列，关闭词性时与 2.1.4 一样去掉 "n. " 之类的前缀
local function strip_pos(gloss)
    if not gloss or gloss == "" then return gloss end
    local s = gloss:gsub("^[A-Za-z]+%.[ \t\r\n\f\v]+", "")
    s = s:gsub(" / [A-Za-z]+%.[ \t\r\n\f\v]+", " / ")
    return s
end

local function release_cache()
    if not cache.loaded then return end
    clear_user_gloss()
    close_buckets()
    cache.offsets, cache.path = nil, nil
    cache.with_pos, cache.plain, cache.hot = {}, {}, {}
    cache.buckets, cache.hot_n = 0, 0
    cache.bucketed, cache.loaded = false, false
end

-- 统一查词入口：语义与原版 `show_pos and with_pos[k] or plain[k]` 相同
local function gloss_for(k, show_pos)
    if cache.bucketed then
        local wp, pl = bucket_lookup(k)
        return (show_pos and wp) or pl or nil
    end
    return show_pos and cache.with_pos[k] or cache.plain[k]
end

local function lookup_en(word, show_pos)
    if not cache.bucketed then return nil end
    local with_pos, plain = bucket_lookup("en|" .. word)
    local lower = ascii_lower(word)
    if not (with_pos or plain) and lower ~= word then
        with_pos, plain = bucket_lookup("en|" .. lower)
    end
    return (show_pos and with_pos) or plain
end

local function ensure_loaded(env)
    if cache.loaded then return true end
    refresh_user_gloss(true)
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
    return ascii_lower(pre):gsub("[ \t\r\n\f\v']", "")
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

local function is_pure_english_word(text)
    return #text >= 2 and #text <= 32 and text:match("^[A-Za-z][A-Za-z0-9._+-]*$") ~= nil
end

local function has_two_typed_letters(cand, ctx)
    local pre = ctx and ctx.input
    if pre and cand.start and cand._end then
        pre = pre:sub(cand.start + 1, cand._end)
    elseif not pre then
        pre = cand.preedit or ""
    end
    return pre:match("[A-Za-z].*[A-Za-z]") ~= nil
end

local function compact_gloss(gloss, max_len, is_zh_gloss)
    if not gloss or gloss == "" or not max_len or max_len <= 0 then
        return gloss
    end
    local limit = is_zh_gloss and math.min(max_len, 18) or max_len
    if utf8_char_count(gloss) <= limit then
        return gloss
    end
    local cleaned_parts = {}
    for part in (gloss .. " / "):gmatch("(.-) / ") do
        local p = part:gsub("[ \t\r\n\f\v]*%b()", ""):gsub(WS, " ")
            :gsub(LEAD_WS, ""):gsub(TRAIL_WS, "")
        if p ~= "" and not p:match("^[a-z]+%.$") then
            table.insert(cleaned_parts, p)
        end
    end
    local s = (#cleaned_parts > 0) and table.concat(cleaned_parts, " / ") or gloss
    if utf8_char_count(s) <= limit then
        return s
    end
    if #cleaned_parts > 1 and utf8_char_count(cleaned_parts[1]) <= limit then
        return cleaned_parts[1]
    end
    local pos = 1
    for _ = 1, limit - 1 do
        local byte = string.byte(s, pos)
        pos = pos + (byte < 0x80 and 1 or byte < 0xE0 and 2 or byte < 0xF0 and 3 or 4)
    end
    local cut = s:sub(1, pos - 1)
    if not is_zh_gloss then
        local space_pos = cut:match("^.*()[ \t\r\n\f\v]")
        if space_pos and space_pos >= math.floor(#cut * 0.5) then
            cut = cut:sub(1, space_pos - 1)
        end
    end
    while true do
        cut = cut:gsub("[ \t\r\n\f\v/,;:]+$", "")
        local last = cut:sub(-3)
        if last ~= "，" and last ~= "；" and last ~= "、" then break end
        cut = cut:sub(1, -4)
    end
    return cut .. "…"
end

function M.init(env)
    local config = env.engine and env.engine.schema and env.engine.schema.config
    env.delimiter = " "
    env.strict_full_pinyin = false
    env.strict_single_char_full_pinyin = true
    env.enable_en_to_zh = true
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
        local en_to_zh = config:get_bool("english_hints/enable_en_to_zh")
        if en_to_zh ~= nil then env.enable_en_to_zh = en_to_zh end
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
        content = content:gsub(WS, "")
        if content == "1" then hints = true end
        if content == "0" then hints = false end
        local key, value = content:match("^([A-Za-z0-9_]+)=([01])$")
        if key == "hints" then hints = value == "1" end
        if key == "pos" then pos = value == "1" end
    end
    for line in fh:lines() do
        local key, value = line:match(
            "^([A-Za-z0-9_]+)[ \t\r\n\f\v]*=[ \t\r\n\f\v]*([01])[ \t\r\n\f\v]*$")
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
        local code, word = line:match("^([^ \t\r\n\f\v]+)\t([^\t]+)$")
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
                local processor = require("phrase_blacklist_processor")
                processor.append_migration_event("R", request[1], request[2], 0)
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
        if ensure_loaded(env) then refresh_user_gloss(false) end
    else
        release_cache()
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
                        local g, mine = user_gloss_zh(text, reading)
                        if not mine then
                            g = gloss_for(text .. "\t" .. reading, show_pos)
                        end
                        if g and g ~= "" then
                            g = apply_context_disambiguation(text, reading, g, show_pos, committed)
                            if mine and not show_pos then g = strip_pos(g) end
                            new_comment = compact_gloss(g, env.max_len, false)
                        end
                    end
                end
            end
            genuine.comment = new_comment
        elseif enabled and env.enable_en_to_zh and cache.loaded and comment == "" then
            local text = cand.text or ""
            if is_pure_english_word(text) and has_two_typed_letters(cand, ctx) then
                local gloss, mine = user_gloss_en(text)
                if not mine then
                    gloss = lookup_en(text, show_pos)
                elseif gloss and not show_pos then
                    gloss = strip_pos(gloss)
                end
                if gloss then
                    local genuine = cand.get_genuine and cand:get_genuine() or cand
                    genuine.comment = compact_gloss(gloss, env.max_len, true)
                end
            end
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
M._lookup_en = lookup_en
M._compact_gloss = compact_gloss
M._bucket_of = bucket_of
M._user_gloss = user
M._parse_user_gloss = parse_user_gloss
M._refresh_user_gloss = refresh_user_gloss
M._strip_pos = strip_pos

function M.fini(env)
    release_cache()
end

return M
