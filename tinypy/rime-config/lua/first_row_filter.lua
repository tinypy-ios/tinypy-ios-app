-- First-row candidate ordering and longer-word promotion for complete pinyin.
-- Keeps #1, user-learned words, common exact homophones, glosses, and typo
-- corrections intact; ranks full-syllable matches and common longer words
-- ahead of rare exact matches and partial matches.

local M = {}

local BUCKET_MAGIC = "# TinyPY-FirstRow-bkt-v1 "
local HOT_MAX = 512
local MAX_SCAN = 24
local EXACT_MULT = 25
local BASE_QUALITY = 2.2
-- Longer words shown before the best remaining exact match gets its turn.
local MAX_LONGER_RUN = 2

local ASCII_LOWER = {}
for byte = 65, 90 do
    ASCII_LOWER[string.char(byte)] = string.char(byte + 32)
end

local function ascii_lower(s)
    return (s:gsub("[A-Z]", ASCII_LOWER))
end

local cache = {
    loaded = false,
    bucketed = false,
    buckets = 0,
    offsets = nil,
    fh = nil,
    hot = {},
    hot_n = 0,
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

local function resolve_bkt_path()
    local sep = path_sep()
    local dirs = {}
    if rime_api and rime_api.get_user_data_dir then
        local ok, d = pcall(rime_api.get_user_data_dir)
        if ok and type(d) == "string" and d ~= "" then table.insert(dirs, d) end
    end
    if rime_api and rime_api.get_shared_data_dir then
        local ok, d = pcall(rime_api.get_shared_data_dir)
        if ok and type(d) == "string" and d ~= "" then table.insert(dirs, d) end
    end
    for _, dir in ipairs(dirs) do
        local p = (dir .. "/data/first_row.bkt"):gsub("/", sep)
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

local function lookup_longer(prefix, custom_path)
    local hit = cache.hot[prefix]
    if hit ~= nil then
        return hit or nil
    end
    if not load_buckets(custom_path) then return nil end
    local b = bucket_of(prefix, cache.buckets)
    local start_off = cache.offsets[b]
    local end_off = cache.offsets[b + 1]
    local result = false
    if end_off > start_off then
        cache.fh:seek("set", start_off)
        local chunk = cache.fh:read(end_off - start_off)
        if chunk then
            local needle = "\n" .. prefix .. "\t"
            local pos = chunk:find(needle, 1, true)
            if pos then
                local line_start = pos + #needle
                local line_end = chunk:find("\n", line_start, true) or (#chunk + 1)
                local payload = chunk:sub(line_start, line_end - 1)
                local items = {}
                for entry in (payload .. "\t"):gmatch("([^\t]+)\t") do
                    local suf, spy, ew = entry:match("^([^|]+)|([^|]+)|([0-9]+)$")
                    if suf and spy and ew then
                        table.insert(items, {
                            suffix = suf,
                            suf_py = spy,
                            weight = tonumber(ew) or 0,
                        })
                    end
                end
                if #items > 0 then result = items end
            end
        end
    end
    if cache.hot_n >= HOT_MAX then
        cache.hot = {}
        cache.hot_n = 0
    end
    cache.hot[prefix] = result
    cache.hot_n = cache.hot_n + 1
    return result or nil
end

local function utf8_cjk_len(s)
    local n = 0
    local i = 1
    local len = #s
    while i <= len do
        local b1 = string.byte(s, i)
        if b1 >= 0xE4 and b1 <= 0xE9 and i + 2 <= len then
            local b2 = string.byte(s, i + 1)
            local b3 = string.byte(s, i + 2)
            local cp = (b1 - 0xE0) * 4096 + (b2 - 0x80) * 64 + (b3 - 0x80)
            if cp < 0x4E00 or cp > 0x9FFF then return nil end
            i = i + 3
            n = n + 1
        else
            return nil
        end
    end
    return n
end

local function normalize_py(raw)
    if not raw or raw == "" then return nil end
    local s = raw:match("^［(.-)］$") or raw
    s = s:gsub("'", " "):gsub("[ \t\r\n]+", " "):gsub("^ +", ""):gsub(" +$", "")
    if s == "" or not s:match("^[a-z ]+$") then return nil end
    return s
end

local function syllable_count(py)
    local n = 0
    for _ in py:gmatch("[a-z]+") do n = n + 1 end
    return n
end

local function is_complete_pinyin(raw, first_cand)
    if not raw or #raw < 4 or not raw:match("^[a-z]+$") then return false, nil end
    if first_cand.start ~= 0 or first_cand._end ~= #raw then return false, nil end
    local clen = utf8_cjk_len(first_cand.text or "")
    if not clen or clen < 2 or clen > 4 then return false, nil end
    local pre = normalize_py(first_cand.preedit)
    if not pre or pre:gsub(" ", "") ~= raw then return false, nil end
    if syllable_count(pre) ~= clen then return false, nil end
    local cmt = normalize_py(first_cand.comment)
    if cmt then
        if cmt ~= pre then return false, nil end
        return true, cmt
    end
    if first_cand.comment and first_cand.comment ~= "" then
        return false, nil
    end
    return true, pre
end

local function is_user_or_pinned(cand)
    local g = cand.get_genuine and cand:get_genuine() or cand
    local t = g.type or cand.type or ""
    if t == "user_phrase" or t == "user_table" then return true end
    if (tonumber(cand.quality) or 0) >= 3.0 then return true end
    return false
end

local function estimate_exact_weight(cand)
    local q = tonumber(cand.quality) or 0
    if q >= BASE_QUALITY then
        return math.max(0, (q - BASE_QUALITY) * 1e8)
    end
    local g = cand.get_genuine and cand:get_genuine() or cand
    local t = g.type or cand.type or ""
    if t == "sentence" or t == "table" then
        return 1000
    end
    return 0
end

function M.func(input, env)
    local ctx = env and env.engine and env.engine.context
    local raw = ctx and ctx.input or ""
    local custom_path = env and env.data_path or nil
    local first_cand = nil
    local active = false
    local head_py = nil
    local pinned = {}
    local full_exact = {}
    local partial = {}
    local seen = {}
    local scanned = 0
    local flushed = false

    local bl_ok, bl_store = pcall(require, "phrase_blacklist_store")
    if not bl_ok then bl_store = nil end

    local function is_blocked(cand_text, preedit)
        if not bl_store or not bl_store.is_deleted then return false end
        local code = bl_store.normalize_code(preedit or raw)
        return code ~= "" and bl_store.is_deleted(code, cand_text)
    end

    local function flush()
        if flushed or not first_cand then return end
        flushed = true
        local merged = {}
        for _, item in ipairs(full_exact) do
            table.insert(merged, item)
        end

        local longer_items = lookup_longer(first_cand.text, custom_path)
        if longer_items and head_py then
            local added = 0
            for idx, item in ipairs(longer_items) do
                local full_text = first_cand.text .. item.suffix
                if not seen[full_text] and not is_blocked(full_text, first_cand.preedit) then
                    seen[full_text] = true
                    local full_py = head_py .. " " .. item.suf_py
                    local cand = Candidate("completion", first_cand.start, first_cand._end,
                        full_text, full_py)
                    cand.preedit = first_cand.preedit
                    table.insert(merged, {
                        cand = cand,
                        score = item.weight,
                        order = 1000 + idx,
                        longer = true,
                    })
                    added = added + 1
                    if added >= 5 then break end
                end
            end
        end

        table.sort(merged, function(a, b)
            if a.score ~= b.score then return a.score > b.score end
            return a.order < b.order
        end)

        -- 苹果 must not be followed by 苹果X alone while 评过 is waiting. Emoji (placed by a
        -- later filter) do not count as words here.
        local longer_run = 0
        for index = 1, #merged do
            if merged[index].longer then
                longer_run = longer_run + 1
            elseif utf8_cjk_len(merged[index].cand.text or "") then
                break
            end
            if longer_run == MAX_LONGER_RUN then
                for later = index + 1, #merged do
                    if not merged[later].longer and utf8_cjk_len(merged[later].cand.text or "") then
                        table.insert(merged, index + 1, table.remove(merged, later))
                        break
                    end
                end
                break
            end
        end

        yield(first_cand)
        for _, cand in ipairs(pinned) do yield(cand) end
        for _, item in ipairs(merged) do yield(item.cand) end
        -- Partial matches: the start of the first word (数据 of 数据线) and single characters help
        -- to pick piece by piece; other partial words (评估 for pingguo) only look wrong.
        local rest = {}
        for _, cand in ipairs(partial) do
            local text = cand.text or ""
            if first_cand.text:sub(1, #text) == text or utf8_cjk_len(text) == 1 then
                yield(cand)
            else
                table.insert(rest, cand)
            end
        end
        for _, cand in ipairs(rest) do yield(cand) end
    end

    for cand in input:iter() do
        if flushed then
            yield(cand)
        elseif not first_cand then
            if is_blocked(cand.text or "", cand.preedit) then
                yield(cand)
            else
                first_cand = cand
                active, head_py = is_complete_pinyin(raw, first_cand)
                if not active then
                    flushed = true
                    yield(first_cand)
                else
                    scanned = 1
                    seen[first_cand.text or ""] = true
                end
            end
        else
            scanned = scanned + 1
            local text = cand.text or ""
            seen[text] = true
            if cand.start == 0 and cand._end == #raw then
                if is_user_or_pinned(cand) then
                    table.insert(pinned, cand)
                else
                    table.insert(full_exact, {
                        cand = cand,
                        score = estimate_exact_weight(cand) * EXACT_MULT,
                        order = scanned,
                    })
                end
            else
                table.insert(partial, cand)
            end
            if scanned >= MAX_SCAN then
                flush()
            end
        end
    end
    if not flushed then
        flush()
    end
end

function M.fini()
    if cache.fh then
        cache.fh:close()
        cache.fh = nil
    end
    cache.loaded = false
    cache.bucketed = false
    cache.offsets = nil
    cache.hot = {}
    cache.hot_n = 0
end

M._bucket_of = bucket_of
M._is_complete_pinyin = is_complete_pinyin
M._lookup_longer = lookup_longer
M._reset_cache = M.fini
return M
