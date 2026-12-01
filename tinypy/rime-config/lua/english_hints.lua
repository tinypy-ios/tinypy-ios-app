-- RimeInput 共享双语释义提示过滤器（跨 Windows 小狼毫 / Android Fcitx5-Rime / macOS / Linux）
-- 依赖 rime_ice 的 translator/spelling_hints + translator/keep_comments: true。
-- 挂载位置：紧跟在 corrector + tinypy_corrector 之后。
--
-- 设计原则（TinyPY 2.1 极简高性能架构）：
-- 1. 优先使用双端原生内置的 OpenCC 二进制词典（tinypy_gloss.ocd2，marisa-trie）：
--    0 MB Lua 堆占用、~50 ms 冷启动、微秒查表、关闭开关自动释放；若 .ocd2 缺失则自动回退单表 TSV；
-- 2. 双向离线随身词典：
--    - 汉→英：多字词（>=2字）按 librime 精确读音分层显示（支持简拼/半拼），单字须全拼防闪烁；
--    - 英→汉：对 melt_eng 产出的纯英文候选（>=2字母）同表查出极简中文释义；
-- 3. 支持可选个人覆盖表 user_english_gloss.tsv（位于用户 RIME 目录，升级不覆盖，填 "-" 可隐藏指定词释义）；
-- 4. 保留 corrector / tinypy_corrector 产出的错音/错字提醒（含声调或汉字）；
-- 5. 对 Android 开关文件做 1 秒节流缓存，消除逐键文件 I/O；UTF-8 安全截断不破字。

local M = {}

local cache = {
    loaded = false,
    mode = nil,        -- "opencc" | "tsv"
    oc = nil,          -- Opencc userdata
    fallback = nil,    -- single Lua table (only when .ocd2 unavailable)
    user_zh = nil,     -- optional personal Zh->En overrides
    user_en = nil,     -- optional personal En->Zh overrides
    override_ts = -1,
    override_val = nil,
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

local function utf8_sub_chars(s, max_chars)
    local n = 0
    local i = 1
    local len = #s
    while i <= len and n < max_chars do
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
    return s:sub(1, i - 1)
end

local function escape_pattern(s)
    return (s:gsub("([%(%)%.%%%+%-%*%?%[%]%^%$])", "%%%1"))
end

local function normalize_reading(raw, delimiter)
    if not raw or raw == "" then return nil end
    local s = raw
    if delimiter and delimiter ~= "" and delimiter ~= " " then
        s = s:gsub(escape_pattern(delimiter), " ")
    end
    s = s:gsub("'", " "):gsub("%s+", " "):gsub("^%s+", ""):gsub("%s+$", "")
    if s == "" or not s:match("^[a-z ]+$") then
        return nil
    end
    return s
end

local function strip_pos(gloss)
    if not gloss or gloss == "" then return gloss end
    local s = gloss:gsub("^%a+%.%s+", "")
    s = s:gsub(" / %a+%.%s+", " / ")
    return s
end

local function decode_opencc_val(raw)
    if not raw or raw == "" then return nil end
    return (raw:gsub("\x1f", " "))
end

local function get_path_sep()
    if rime_api and rime_api.get_distribution_code_name then
        local ok, dist = pcall(rime_api.get_distribution_code_name)
        if ok and type(dist) == "string" and dist:lower():match("weasel") then
            return "\\"
        end
    end
    return "/"
end

local function resolve_file(rel_path, explicit_path)
    local sep = get_path_sep()
    local candidates = {}
    if explicit_path and explicit_path ~= "" then
        table.insert(candidates, explicit_path)
    end
    if rime_api and rime_api.get_user_data_dir then
        local ok, dir = pcall(rime_api.get_user_data_dir)
        if ok and type(dir) == "string" and dir ~= "" then
            local p = (dir .. "/" .. rel_path):gsub("/", sep)
            table.insert(candidates, p)
        end
    end
    if rime_api and rime_api.get_shared_data_dir then
        local ok, dir = pcall(rime_api.get_shared_data_dir)
        if ok and type(dir) == "string" and dir ~= "" then
            local p = (dir .. "/" .. rel_path):gsub("/", sep)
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

local function load_user_overrides()
    local uzh = {}
    local uen = {}
    local has_any = false
    local path = resolve_file("user_english_gloss.tsv", nil)
    if not path then
        cache.user_zh = nil
        cache.user_en = nil
        return
    end
    local fh = io.open(path, "r")
    if not fh then
        cache.user_zh = nil
        cache.user_en = nil
        return
    end
    for line in fh:lines() do
        line = line:gsub("\r$", "")
        if line ~= "" and line:sub(1, 1) ~= "#" then
            local c1, c2, c3 = line:match("^([^\t]+)\t([^\t]+)\t([^\t]*)$")
            if c1 and c2 then
                c1 = c1:gsub("^%s+", ""):gsub("%s+$", "")
                c2 = c2:gsub("^%s+", ""):gsub("%s+$", "")
                c3 = (c3 or ""):gsub("^%s+", ""):gsub("%s+$", "")
                if c1:lower() == "en" and c2 ~= "" then
                    uen[c2] = c3
                    uen[c2:lower()] = c3
                    has_any = true
                elseif c1 ~= "" and c2 ~= "" then
                    local rk = (c2 == "*") and "*" or c2:lower():gsub("%s+", "_")
                    uzh[c1 .. "|" .. rk] = c3
                    has_any = true
                end
            end
        end
    end
    fh:close()
    if has_any then
        cache.user_zh = uzh
        cache.user_en = uen
    else
        cache.user_zh = nil
        cache.user_en = nil
    end
end

local function release_cache()
    if not cache.loaded then return end
    cache.oc = nil
    cache.fallback = nil
    cache.user_zh = nil
    cache.user_en = nil
    cache.mode = nil
    cache.loaded = false
end

local function ensure_loaded(env)
    if cache.loaded then return true end
    load_user_overrides()

    -- Preferred backend: native OpenCC marisa-trie (.ocd2), 0 MB Lua heap
    if Opencc and not (env and env.force_tsv) then
        local cfg = (env and env.opencc_config) or "tinypy_gloss.json"
        local ok, oc = pcall(Opencc, cfg)
        if ok and oc then
            cache.oc = oc
            cache.mode = "opencc"
            cache.loaded = true
            return true
        end
    end

    -- Fallback backend: single Lua table from data/english_gloss.tsv
    local path = resolve_file("data/english_gloss.tsv", env and env.data_path)
    if not path then return false end
    local fh = io.open(path, "r")
    if not fh then return false end
    local header = fh:read("*l")
    if not header or not header:match("^# RimeInput%-English%-v1") then
        fh:close()
        return false
    end
    local tbl = {}
    for line in fh:lines() do
        line = line:gsub("\r$", "")
        if line ~= "" and line:sub(1, 1) ~= "#" then
            local w, r, wp, pl = line:match("^([^\t]+)\t([^\t]+)\t([^\t]*)\t([^\t]*)$")
            if w and r then
                local v = (wp and wp ~= "") and wp or pl
                if v and v ~= "" then
                    tbl[w .. "|" .. r:gsub(" ", "_")] = v
                end
            end
        end
    end
    fh:close()
    cache.fallback = tbl
    cache.mode = "tsv"
    cache.loaded = true
    return true
end

local function lookup_raw(key)
    if cache.mode == "opencc" and cache.oc then
        local res = cache.oc:convert_word(key)
        if res and res[1] then
            return decode_opencc_val(res[1])
        end
        return nil
    elseif cache.mode == "tsv" and cache.fallback then
        return cache.fallback[key]
    end
    return nil
end

local function lookup_zh(word, reading)
    local rk = reading:gsub(" ", "_")
    local key = word .. "|" .. rk
    if cache.user_zh then
        local ov = cache.user_zh[key]
        if ov == nil then ov = cache.user_zh[word .. "|*"] end
        if ov ~= nil then
            if ov == "" or ov == "-" or ov == "NONE" then return nil end
            return ov
        end
    end
    return lookup_raw(key)
end

local function lookup_en(word)
    if cache.user_en then
        local ov = cache.user_en[word]
        if ov == nil then ov = cache.user_en[word:lower()] end
        if ov ~= nil then
            if ov == "" or ov == "-" or ov == "NONE" then return nil end
            return ov
        end
    end
    local g = lookup_raw("en|" .. word)
    if g then return g end
    local lw = word:lower()
    if lw ~= word then
        return lookup_raw("en|" .. lw)
    end
    return nil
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

local function apply_context_disambiguation(word, reading, gloss, committed_text)
    if word == "花" and reading == "hua" and committed_text and committed_text ~= "" then
        if committed_text:sub(-3) == "朵" or committed_text:sub(-3) == "束" then
            return "n. flower"
        end
    end
    return gloss
end

local function is_pure_english_word(text)
    return #text >= 2 and #text <= 32 and text:match("^[A-Za-z][A-Za-z0-9._+-]*$") ~= nil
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
        local p = part:gsub("%s*%b()", ""):gsub("%s+", " "):gsub("^%s+", ""):gsub("%s+$", "")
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
    local cut = utf8_sub_chars(s, limit - 1)
    if not is_zh_gloss then
        local space_pos = cut:match("^.*()%s")
        if space_pos and space_pos >= math.floor(#cut * 0.5) then
            cut = cut:sub(1, space_pos - 1)
        end
    end
    cut = cut:gsub("[%s/,;:，；、]+$", "")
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
    env.opencc_config = "tinypy_gloss.json"
    env.force_tsv = false
    if config then
        local d = config:get_string("speller/delimiter")
        if d and #d > 0 and d:sub(1, 1) ~= " " then
            env.delimiter = d:sub(1, 1)
        end
        local strict = config:get_bool("english_hints/strict_full_pinyin")
        if strict ~= nil then env.strict_full_pinyin = strict end
        local strict_single = config:get_bool("english_hints/strict_single_char_full_pinyin")
        if strict_single ~= nil then env.strict_single_char_full_pinyin = strict_single end
        local en2zh = config:get_bool("english_hints/enable_en_to_zh")
        if en2zh ~= nil then env.enable_en_to_zh = en2zh end
        local ml = config:get_int("english_hints/max_len")
        if ml and ml > 0 then env.max_len = ml end
        local custom_path = config:get_string("english_hints/data_path")
        if custom_path and custom_path ~= "" then env.data_path = custom_path end
        local oc_cfg = config:get_string("english_hints/opencc_config")
        if oc_cfg and oc_cfg ~= "" then env.opencc_config = oc_cfg end
    end
end

local function read_android_override()
    local now = os.time()
    if cache.override_ts == now then
        return cache.override_val
    end
    cache.override_ts = now
    if not (rime_api and rime_api.get_user_data_dir) then
        cache.override_val = nil
        return nil
    end
    local ok, dir = pcall(rime_api.get_user_data_dir)
    if not ok or type(dir) ~= "string" or dir == "" then
        cache.override_val = nil
        return nil
    end
    local fh = io.open(dir .. "/english_hints_override.txt", "r")
    if not fh then
        cache.override_val = nil
        return nil
    end
    local content = fh:read("*l")
    fh:close()
    if content then
        content = content:gsub("%s+", "")
        if content == "1" then
            cache.override_val = true
            return true
        end
        if content == "0" then
            cache.override_val = false
            return false
        end
    end
    cache.override_val = nil
    return nil
end

function M.func(input, env)
    local ctx = env.engine and env.engine.context
    local override = read_android_override()
    local enabled
    if override ~= nil then
        enabled = override
    else
        enabled = not (ctx and ctx:get_option("hide_english_hints"))
    end
    local show_pos = not (ctx and ctx:get_option("hide_english_pos"))

    if enabled then
        ensure_loaded(env)
    else
        release_cache()
    end

    local committed = ""
    if enabled and ctx and ctx.get_commit_text then
        local ok, txt = pcall(function() return ctx:get_commit_text() end)
        if ok and type(txt) == "string" then
            committed = txt
        end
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
                        local compact_pre = extract_compact_preedit(cand, ctx)
                        allow = (#compact_pre >= 2)
                    end
                    if allow then
                        local g = lookup_zh(text, reading)
                        if g and g ~= "" then
                            g = apply_context_disambiguation(text, reading, g, committed)
                            if not show_pos then g = strip_pos(g) end
                            new_comment = compact_gloss(g, env.max_len, false)
                        end
                    end
                end
            end
            genuine.comment = new_comment
        elseif enabled and env.enable_en_to_zh and cache.loaded and comment == "" then
            -- Bidirectional En->Zh gloss for melt_eng pure English candidates
            local text = cand.text or ""
            if is_pure_english_word(text) then
                local compact_pre = extract_compact_preedit(cand, ctx)
                if #compact_pre >= 2 then
                    local g = lookup_en(text)
                    if g and g ~= "" then
                        if not show_pos then g = strip_pos(g) end
                        local genuine = cand.get_genuine and cand:get_genuine() or cand
                        genuine.comment = compact_gloss(g, env.max_len, true)
                    end
                end
            end
        end
        yield(cand)
    end
end

-- Helpers exposed for offline unit testing
M._cache = cache
M._normalize_reading = normalize_reading
M._utf8_char_count = utf8_char_count
M._utf8_sub_chars = utf8_sub_chars
M._strip_pos = strip_pos
M._ensure_loaded = ensure_loaded
M._release_cache = release_cache

return M
