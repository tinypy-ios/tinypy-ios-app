-- Next-word prediction (联想) processor after a commit with an empty composition.
-- Reads data/next_word.bkt on demand (< 0.2 MiB RAM, < 0.1 ms lookup).
-- Default on; switchable off via next_word_override.txt or RIME option hide_next_word.
-- Clears immediately on any letter, digit, punctuation, space, delete, or escape
-- without swallowing the key.

local M = {}

local kNoop = 2
local BUCKET_MAGIC = "# TinyPY-NextWord-bkt-v1 "
local HOT_MAX = 512
local MAX_RESULTS = 5

local ASCII_LOWER = {}
for byte = 65, 90 do
    ASCII_LOWER[string.char(byte)] = string.char(byte + 32)
end

local function ascii_lower(s)
    return (s:gsub("[A-Z]", ASCII_LOWER))
end

local MODIFIER_KEYS = {
    Shift_L = true, Shift_R = true,
    Control_L = true, Control_R = true,
    Alt_L = true, Alt_R = true,
    Meta_L = true, Meta_R = true,
    Super_L = true, Super_R = true,
    Caps_Lock = true,
}

local cache = {
    loaded = false,
    bucketed = false,
    buckets = 0,
    offsets = nil,
    fh = nil,
    hot = {},
    hot_n = 0,
    s2t = nil,
    t2s = nil,
}

local function path_sep()
    if rime_api and rime_api.get_distribution_code_name then
        local ok, dist = pcall(rime_api.get_distribution_code_name)
        if ok and type(dist) == "string" and ascii_lower(dist):match("weasel") then
            return "\\"
        end
    end
    return "/"
end

local function user_data_dir()
    if rime_api and rime_api.get_user_data_dir then
        local ok, d = pcall(rime_api.get_user_data_dir)
        if ok and type(d) == "string" and d ~= "" then return d end
    end
    return nil
end

local function resolve_bkt_path()
    local sep = path_sep()
    local dirs = {}
    local ud = user_data_dir()
    if ud then table.insert(dirs, ud) end
    if rime_api and rime_api.get_shared_data_dir then
        local ok, d = pcall(rime_api.get_shared_data_dir)
        if ok and type(d) == "string" and d ~= "" then table.insert(dirs, d) end
    end
    for _, dir in ipairs(dirs) do
        local p = (dir .. "/data/next_word.bkt"):gsub("/", sep)
        local fh = io.open(p, "rb")
        if fh then
            fh:close()
            return p
        end
    end
    return nil
end

local function load_buckets(custom_path)
    if cache.loaded then return cache.bucketed end
    cache.loaded = true
    local path = custom_path or resolve_bkt_path()
    if not path then return false end
    local fh = io.open(path, "rb")
    if not fh then return false end
    local header = fh:read("*l")
    if not header or header:sub(1, #BUCKET_MAGIC) ~= BUCKET_MAGIC then
        fh:close()
        return false
    end
    local buckets = tonumber(header:sub(#BUCKET_MAGIC + 1))
    if not buckets or buckets < 1 then
        fh:close()
        return false
    end
    local offsets = {}
    for i = 0, buckets do
        local line = fh:read("*l")
        local off = line and tonumber(line)
        if not off then
            fh:close()
            return false
        end
        offsets[i] = off
    end
    cache.bucketed = true
    cache.buckets = buckets
    cache.offsets = offsets
    cache.fh = fh
    return true
end

local function bucket_of(key, buckets)
    local h = 0
    for i = 1, #key do
        h = (h * 31 + string.byte(key, i)) % 65521
    end
    return h % buckets
end

local function lookup_exact(key, custom_path)
    local hit = cache.hot[key]
    if hit ~= nil then
        return hit or nil
    end
    if not load_buckets(custom_path) then return nil end
    local b = bucket_of(key, cache.buckets)
    local start_off = cache.offsets[b]
    local end_off = cache.offsets[b + 1]
    local result = false
    if end_off > start_off then
        cache.fh:seek("set", start_off)
        local chunk = cache.fh:read(end_off - start_off)
        if chunk then
            local needle = "\n" .. key .. "\t"
            local pos = chunk:find(needle, 1, true)
            if pos then
                local line_start = pos + #needle
                local line_end = chunk:find("\n", line_start, true) or (#chunk + 1)
                local payload = chunk:sub(line_start, line_end - 1)
                local words = {}
                for w in (payload .. "\t"):gmatch("([^\t]+)\t") do
                    if w ~= "" then
                        table.insert(words, w)
                        if #words >= MAX_RESULTS then break end
                    end
                end
                if #words > 0 then result = words end
            end
        end
    end
    if cache.hot_n >= HOT_MAX then
        cache.hot = {}
        cache.hot_n = 0
    end
    cache.hot[key] = result
    cache.hot_n = cache.hot_n + 1
    return result or nil
end

local function extract_cjk_chars(text)
    local chars = {}
    local i = 1
    local len = #text
    while i <= len do
        local b1 = string.byte(text, i)
        if b1 < 0x80 then
            return nil
        elseif b1 < 0xE0 then
            return nil
        elseif b1 < 0xF0 and i + 2 <= len then
            local b2 = string.byte(text, i + 1)
            local b3 = string.byte(text, i + 2)
            local cp = (b1 - 0xE0) * 4096 + (b2 - 0x80) * 64 + (b3 - 0x80)
            if cp < 0x4E00 or cp > 0x9FFF then return nil end
            table.insert(chars, text:sub(i, i + 2))
            i = i + 3
        else
            return nil
        end
    end
    return chars
end

-- starts[i] is true when chars[i] begins a committed word. A key must begin where a word
-- begins: 喝水 never looks up 水 (水平, 水果), and 对不起 + 了 never looks up 起了.
-- The last two characters of one longer word are the exception (中国人民 -> 人民).
local function lookup_next_words(chars, custom_path, starts)
    if not chars or #chars == 0 then return nil end
    local n = #chars
    starts = starts or {true}
    local last = n
    while last > 1 and not starts[last] do last = last - 1 end
    local keys = {}
    for len = math.min(3, n), 1, -1 do
        local from = n - len + 1
        if starts[from] or (len >= 2 and from > last) then
            table.insert(keys, table.concat(chars, "", from, n))
        end
    end
    local out = {}
    local seen = {}
    for _, k in ipairs(keys) do
        local words = lookup_exact(k, custom_path)
        if words then
            for _, w in ipairs(words) do
                if not seen[w] then
                    seen[w] = true
                    table.insert(out, w)
                    if #out >= MAX_RESULTS then return out end
                end
            end
        end
    end
    return #out > 0 and out or nil
end

local function read_override_file()
    local ud = user_data_dir()
    if not ud then return nil end
    local sep = path_sep()
    local p = (ud .. "/next_word_override.txt"):gsub("/", sep)
    local fh = io.open(p, "rb")
    if not fh then return nil end
    local content = fh:read(64) or ""
    fh:close()
    local v = content:gsub("[ \t\r\n]+", "")
    if v == "0" or v == "next_word=0" then return false end
    if v == "1" or v == "next_word=1" then return true end
    return nil
end

local function is_enabled(ctx)
    if ctx and ctx:get_option("ascii_mode") then return false end
    local ov = read_override_file()
    if ov ~= nil then return ov end
    if ctx and ctx:get_option("hide_next_word") then return false end
    return true
end

local function has_next_word_segment(ctx)
    if not ctx or ctx.composition:empty() then return false end
    local seg = ctx.composition:back()
    return seg ~= nil and seg:has_tag("next_word")
end

local function convert(text, direction)
    if cache[direction] == nil then
        cache[direction] = false
        if Opencc then
            local ok, cc = pcall(Opencc, direction .. ".json")
            if ok and cc then cache[direction] = cc end
        end
    end
    local cc = cache[direction]
    if cc then
        local ok, result = pcall(function() return cc:convert(text) end)
        if ok and result and result ~= "" then return result end
    end
    return text
end

-- A prediction has no input code. Check all readings and both spellings
-- each time the menu opens, without mutating the cached bucket or recovery hits.
local function visible_words(words, ctx, store)
    local traditional = ctx:get_option("traditionalization")
    local out = {}
    for _, w in ipairs(words) do
        local multi = store.utf8_len(w) > 1
        local deleted = multi and store.has_word_deleted(w)
        local check_tw = multi and not deleted and next(store.map) ~= nil
        local tw = (traditional or check_tw) and convert(w, "s2t") or w
        if not deleted and not (check_tw and tw ~= w and store.has_word_deleted(tw)) then
            table.insert(out, traditional and tw or w)
        end
    end
    return out
end

function M.init(env)
    local store = require("phrase_blacklist_store")
    env.recent_chars = {}
    env.recent_starts = {}
    env.pending_commit = false
    env.self_updating = false

    local ctx = env.engine and env.engine.context
    if not ctx then return end

    env.commit_conn = ctx.commit_notifier:connect(function(c)
        if not is_enabled(c) then
            env.recent_chars = {}
            env.pending_commit = false
            return
        end
        local text = c:get_commit_text() or ""
        if c:get_option("traditionalization") then text = convert(text, "t2s") end
        local chars = extract_cjk_chars(text)
        if not chars or #chars == 0 then
            env.recent_chars = {}
            env.pending_commit = false
            return
        end
        if #env.recent_chars == 0 then env.recent_starts = {} end
        for i, ch in ipairs(chars) do
            table.insert(env.recent_chars, ch)
            table.insert(env.recent_starts, i == 1)
        end
        while #env.recent_chars > 4 do
            table.remove(env.recent_chars, 1)
            table.remove(env.recent_starts, 1)
        end
        env.pending_commit = true
    end)

    env.update_conn = ctx.update_notifier:connect(function(c)
        if env.self_updating then return end
        if not env.pending_commit then return end
        if not c.composition:empty() or (c.input and c.input ~= "") then
            return
        end
        env.pending_commit = false
        if not is_enabled(c) then
            env.recent_chars = {}
            return
        end
        local words = lookup_next_words(env.recent_chars, env.data_path, env.recent_starts)
        if not words or #words == 0 then return end
        words = visible_words(words, c, store)
        if #words == 0 then return end

        local seg = Segment(0, 0)
        seg.tags = Set{"next_word", "placeholder"}
        local menu = Menu()
        if menu and menu.add_translation and Translation then
            local tr = Translation(function()
                for _, w in ipairs(words) do
                    yield(Candidate("next_word", 0, 0, w, ""))
                end
            end)
            menu:add_translation(tr)
            seg.menu = menu
            env.self_updating = true
            c.composition:push_back(seg)
            local back = c.composition:back()
            if back then back.menu = menu end
            env.self_updating = false
        end
    end)
end

function M.fini(env)
    if env and env.commit_conn then env.commit_conn:disconnect() end
    if env and env.update_conn then env.update_conn:disconnect() end
end

function M.func(key, env)
    if key and key.release and key:release() then
        return kNoop
    end
    local repr = key and key.repr and key:repr() or ""
    if MODIFIER_KEYS[repr] then
        return kNoop
    end
    local ctx = env and env.engine and env.engine.context
    if has_next_word_segment(ctx) then
        env.self_updating = true
        ctx:clear()
        env.self_updating = false
        env.recent_chars = {}
        env.pending_commit = false
    elseif ctx and ctx.composition:empty() then
        env.recent_chars = {}
        env.pending_commit = false
    end
    return kNoop
end

M._bucket_of = bucket_of
M._extract_cjk_chars = extract_cjk_chars
M._lookup_next_words = lookup_next_words
M._reset_cache = function()
    if cache.fh then
        cache.fh:close()
        cache.fh = nil
    end
    cache.loaded = false
    cache.bucketed = false
    cache.offsets = nil
    cache.hot = {}
    cache.hot_n = 0
    cache.s2t = nil
    cache.t2s = nil
end
return M
