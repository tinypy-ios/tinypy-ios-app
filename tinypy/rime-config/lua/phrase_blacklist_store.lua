-- RimeInput 共享删词黑名单存储模块（processor 与 filter 共享同一份内存表）
-- 格式：<user_data_dir>/deleted_phrases.tsv，每行 `code<TAB>word` 或 `code<TAB>word<TAB>hits`，UTF-8，跨平台通用。
-- 规则（对齐 TinyPY 习惯）：
-- 1. 仅屏蔽多字词，单字永远拒绝删除；
-- 2. 按「无空格拼音 + 词组」精确屏蔽（如在简拼 ok 下删「藕块」，不影响全拼 oukuai 正常打出「藕块」）；
-- 3. 以后用户通过全拼/分段明确再次打出同一词组累计达到阈值（默认 2 次）时，自动解除匹配该读音的简拼/全拼屏蔽，
--    同时按音节首字母前缀校验，避免误伤同形异音词（如 hang zhang 不会误解除 xz 下的记录）。

local S = {}

S.loaded = false
S.path = nil
S.map = {} -- map["code\tword"] = recovery_hits (integer >= 0; nil means not deleted)
local windows = package.config:sub(1, 1) == "\\"

function S.utf8_len(s)
    if not s then return 0 end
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

function S.normalize_code(code)
    if not code then return "" end
    return code:lower():gsub("[^a-z]", "")
end

function S.split_syllables(text)
    local out = {}
    if not text or text == "" then return out end
    for syl in text:lower():gmatch("[a-z]+") do
        table.insert(out, syl)
    end
    return out
end

-- 严格音节前缀匹配：检查 deleted_code 是否可切分为与 syllables 一一对应的非空前缀序列。
-- 例：syllables={"ou","kuai"} 匹配 "ok"、"ouk"、"oukuai"；
--     syllables={"zhong","shi"} 匹配 "zs"、"zhsh"、"zhs"、"zhongshi"；
--     syllables={"hang","zhang"} 不匹配 "xz"（保护多音字）。
function S.syllables_match_code(syllables, deleted_code)
    local nc = S.normalize_code(deleted_code)
    if nc == "" or not syllables or #syllables == 0 then
        return false
    end
    if table.concat(syllables) == nc then
        return true
    end
    local n = #syllables
    local clen = #nc
    if clen < n then
        return false
    end
    local memo = {}
    local function dfs(si, ci)
        if si > n then
            return ci > clen
        end
        local rem_syls = n - si + 1
        local rem_chars = clen - ci + 1
        if rem_chars < rem_syls then
            return false
        end
        local mk = si * 1024 + ci
        local cached = memo[mk]
        if cached ~= nil then
            return cached
        end
        local syl = syllables[si]
        local max_len = math.min(#syl, rem_chars - (rem_syls - 1))
        for len = 1, max_len do
            if nc:sub(ci, ci + len - 1) == syl:sub(1, len) then
                if dfs(si + 1, ci + len) then
                    memo[mk] = true
                    return true
                end
            else
                break
            end
        end
        memo[mk] = false
        return false
    end
    return dfs(1, 1)
end

-- 无空格兜底匹配（仅当拿不到分音节 script_text 时使用）：
-- 要求首字母一致、deleted_code 长度不超过 raw_code 且字符按序出现。
function S.code_matches_commit(deleted_code, syllables, raw_code)
    local dc = S.normalize_code(deleted_code)
    local rc = S.normalize_code(raw_code)
    if dc == "" then return false end
    if rc ~= "" and dc == rc then return true end
    if syllables and #syllables >= 2 then
        return S.syllables_match_code(syllables, dc)
    end
    if rc ~= "" and #dc >= 2 and #dc <= #rc and dc:sub(1, 1) == rc:sub(1, 1) then
        local j = 1
        for i = 1, #rc do
            if rc:sub(i, i) == dc:sub(j, j) then
                j = j + 1
                if j > #dc then return true end
            end
        end
    end
    return false
end

function S.resolve_path(override_path)
    if override_path and override_path ~= "" then
        return override_path
    end
    local sep = "/"
    if rime_api and rime_api.get_distribution_code_name then
        local ok, dist = pcall(rime_api.get_distribution_code_name)
        if ok and type(dist) == "string" and dist:lower():match("weasel") then
            sep = "\\"
        end
    end
    if rime_api and rime_api.get_user_data_dir then
        local ok, dir = pcall(rime_api.get_user_data_dir)
        if ok and type(dir) == "string" and dir ~= "" then
            local p = (dir .. "/deleted_phrases.tsv"):gsub("/", sep)
            return p
        end
    end
    return "deleted_phrases.tsv"
end

local apply_incoming
local checked_at

function S.load(override_path, force)
    local target = S.resolve_path(override_path)
    if S.loaded and not force and S.path == target then
        return true
    end
    S.path = target
    S.map = {}
    local fh = io.open(target, "r")
    if not fh and windows then
        -- A Windows writer may have stopped between moving the old file and publishing the new one.
        fh = io.open(target .. ".previous", "r")
    end
    if fh then
        for line in fh:lines() do
            line = line:gsub("\r$", "")
            if line ~= "" and line:sub(1, 1) ~= "#" then
                local code, word, hits_str = line:match("^([^\t]+)\t([^\t]+)\t?(%d*)$")
                if code and word and S.utf8_len(word) > 1 then
                    local nc = S.normalize_code(code)
                    if nc ~= "" then
                        local hits = tonumber(hits_str) or 0
                        local key = nc .. "\t" .. word
                        local prev = S.map[key]
                        if prev == nil or hits > prev then
                            S.map[key] = hits
                        end
                    end
                end
            end
        end
        fh:close()
    end
    S.loaded = true
    apply_incoming()
    return true
end

local function replace_snapshot(tmp, path)
    if not windows then
        return os.rename(tmp, path)
    end

    -- Windows Lua cannot rename over an existing file. Keep the old snapshot until publish.
    local previous = path .. ".previous"
    local current = io.open(path, "rb")
    if current then
        if not current:close() then return false end
        local removed, _, errno = os.remove(previous)
        if not removed and errno ~= 2 then return false end -- ENOENT
        if not os.rename(path, previous) then return false end
    end
    if not os.rename(tmp, path) then
        if current and not os.rename(previous, path) then
            -- Keep the backup for load() if Windows will not let us move it back.
            return false
        end
        return false
    end
    -- The canonical snapshot is committed. A leftover backup is harmless and tried again on save.
    os.remove(previous)
    return true
end

local function write_snapshot(fh)
    local keys = {}
    for k in pairs(S.map) do
        table.insert(keys, k)
    end
    table.sort(keys)

    if not fh:write("# RimeInput-DeletedPhrases-v1\n") then return false end
    for _, k in ipairs(keys) do
        local hits = S.map[k]
        local suffix = hits > 0 and "\t" .. tostring(hits) or ""
        if not fh:write(k, suffix, "\n") then return false end
    end
    return true
end

function S.save()
    if not S.path or S.path == "" then return false end
    local tmp = S.path .. ".tmp"
    local fh = io.open(tmp, "wb")
    if not fh then return false end

    local written = write_snapshot(fh)
    local flushed = written and fh:flush()
    local closed = fh:close()
    if not (written and flushed and closed and replace_snapshot(tmp, S.path)) then
        os.remove(tmp)
        return false
    end
    return true
end

-- Only the keyboard publishes the live v1 snapshot. The app drops a v2
-- snapshot beside it. Claim by rename so a newer delivery survives this pass.
local function merge_incoming(path)
    local log = S.path:gsub("deleted_phrases%.tsv$", ".tinypy-blacklist-events.tsv")
    if log == S.path then return false end
    local events = {}
    local fh, _, err = io.open(log, "rb")
    if fh then
        for line in fh:lines() do
            local ts, op, key, hits, decision = line:match(
                "^([0-9]+)\t([DR])\t([^\t]+\t[^\t]+)\t([0-9]+)\t?([0-9]*)\r?$")
            if not ts then fh:close(); return false end
            events[key] = {tonumber(ts), op == "R" and -1 or tonumber(hits), decision}
        end
        fh:close()
    elseif err ~= 2 then
        return false
    end

    fh = io.open(path, "rb")
    if not fh then return false end
    local updated = {}
    for key, hits in pairs(S.map) do updated[key] = hits end
    for line in fh:lines() do
        local code, word, h, t = line:match("^([a-z]+)\t([^\t]+)\t(%-?[0-9]+)\t([0-9]+)\r?$")
        if code and S.utf8_len(word) > 1 then
            local key = code .. "\t" .. word
            local hits, stamp = tonumber(h), tonumber(t)
            local prev = events[key]
            local old_time = prev and prev[1] or 0
            local old_hits = prev and prev[2] or updated[key]
            if stamp > old_time or (stamp == old_time and
                (not old_hits or hits == -1 or (old_hits >= 0 and hits >= old_hits))) then
                -- Keep local decision identity when replaying a committed change.
                local decision = prev and prev[3] or ""
                if stamp > old_time or not prev then
                    decision = tostring(stamp * 1000000 + 1)
                end
                events[key] = {stamp, hits, decision}
                if hits == -1 then updated[key] = nil else updated[key] = hits end
            end
        end
    end
    fh:close()

    local keys = {}
    for key in pairs(events) do keys[#keys + 1] = key end
    table.sort(keys)
    local tmp = log .. ".tmp"
    fh = io.open(tmp, "wb")
    if not fh then return false end
    for _, key in ipairs(keys) do
        local stamp, hits, decision = table.unpack(events[key])
        if not fh:write(stamp, hits == -1 and "\tR\t" or "\tD\t", key, "\t",
            math.max(hits, 0), decision ~= "" and ("\t" .. decision) or "", "\n") then
            fh:close()
            os.remove(tmp)
            return false
        end
    end
    if not fh:close() or not replace_snapshot(tmp, log) then return false end
    local previous = S.map
    S.map = updated
    if S.save() then return true end
    S.map = previous
    return false
end

apply_incoming = function()
    checked_at = os.time()
    if not S.path then return end
    local pending = S.path .. ".incoming"
    local claimed = pending .. ".claimed"
    for _ = 1, 2 do
        local fh = io.open(claimed, "rb")
        if fh then
            fh:close()
        else
            fh = io.open(pending, "rb")
            if not fh then return end
            fh:close()
            if not os.rename(pending, claimed) then return end
        end
        if not merge_incoming(claimed) or not os.remove(claimed) then return end
    end
end

function S.is_deleted(code, word)
    if S.loaded and os.time() ~= checked_at then apply_incoming() end
    if not S.loaded then S.load() end
    if S.utf8_len(word) <= 1 then return false end
    local nc = S.normalize_code(code)
    if nc == "" then return false end
    return S.map[nc .. "\t" .. word] ~= nil
end

function S.has_word_deleted(word)
    if not S.loaded then S.load() end
    if S.utf8_len(word) <= 1 then return false end
    local suffix = "\t" .. word
    local slen = #suffix
    for k, v in pairs(S.map) do
        if v ~= nil and #k > slen and k:sub(-slen) == suffix then
            return true
        end
    end
    return false
end

function S.add(code, word)
    if not S.loaded then S.load() end
    if S.utf8_len(word) <= 1 then return false end
    local nc = S.normalize_code(code)
    if nc == "" then return false end
    local key = nc .. "\t" .. word
    local previous = S.map[key]
    if previous == 0 then return true end
    -- Reset recovery hit counter to 0 whenever the user explicitly deletes again.
    S.map[key] = 0
    if S.save() then return true end
    S.map[key] = previous
    return false
end

function S.remove(code, word)
    if not S.loaded then S.load() end
    local nc = S.normalize_code(code)
    if nc == "" then return false end
    local key = nc .. "\t" .. word
    local previous = S.map[key]
    if previous == nil then return false end
    S.map[key] = nil
    if S.save() then return true end
    S.map[key] = previous
    return false
end

-- 记录一次明确提交多字词的恢复计数：
-- 遍历黑名单中所有 word 相同且读音匹配（精确一致或音节前缀/简拼匹配）的条目，
-- 命中计数 +1；累计达到 threshold（默认 2）次则自动解除屏蔽。
-- 返回：touched（命中的条目数）, recovered（解除屏蔽的条目数）
function S.record_commit_recovery(word, syllables, raw_code, threshold)
    if not S.loaded then S.load() end
    if S.utf8_len(word) <= 1 then return 0, 0 end
    local limit = tonumber(threshold) or 2
    if limit < 1 then limit = 1 end

    local suffix = "\t" .. word
    local slen = #suffix
    local matched_keys = {}
    local previous = {}
    for k, v in pairs(S.map) do
        if v ~= nil and #k > slen and k:sub(-slen) == suffix then
            local dc = k:sub(1, #k - slen)
            if S.code_matches_commit(dc, syllables, raw_code) then
                table.insert(matched_keys, k)
                previous[k] = v
            end
        end
    end

    if #matched_keys == 0 then
        return 0, 0
    end

    local recovered = 0
    for _, k in ipairs(matched_keys) do
        local next_hits = previous[k] + 1
        if next_hits >= limit then
            S.map[k] = nil
            recovered = recovered + 1
        else
            S.map[k] = next_hits
        end
    end
    if not S.save() then
        for k, v in pairs(previous) do S.map[k] = v end
        return 0, 0
    end
    return #matched_keys, recovered
end

return S
