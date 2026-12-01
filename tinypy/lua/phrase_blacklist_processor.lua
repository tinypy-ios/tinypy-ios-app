-- RimeInput 删词处理器：
-- 1. 响应 Control+Shift+Delete（由小狼毫候选窗右键补丁或安卓长按候选触发，也可键盘直接按）；
-- 2. 拒绝删除单字，仅删除多字词；
-- 3. 同步尝试从 librime userdb 删除该词，并将 (code, word) 写入共享 deleted_phrases.tsv；
-- 4. 监听提交事件：若用户之后重新打出同一多字词（支持全拼整词提交、分段组词提交、以及连续单字拼出），
--    按读音前缀匹配对应简拼/全拼黑名单条目，累计达到 recover_threshold（默认 2 次）自动解除隐藏。

local store = require("phrase_blacklist_store")
local M = {}

local kRejected = 0
local kAccepted = 1
local kNoop = 2

local function compact_event_log(path, kind, code, word, hits)
    local baseline_path = path:gsub("%.tinypy%-blacklist%-events%.tsv$",
        ".tinypy-blacklist-baseline.tsv")
    local baseline = {}
    local baseline_fh = io.open(baseline_path, "rb")
    if baseline_fh then
        for line in baseline_fh:lines() do
            local bcode, bword, bhits = line:match("^([^\t]+)\t([^\t]+)\t?(%d*)$")
            if bcode and bword then
                bcode = store.normalize_code(bcode)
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
                local ekey = store.normalize_code(ecode) .. "\t" .. eword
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
    local key = store.normalize_code(code) .. "\t" .. word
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
    local path = store.resolve_path(nil)
    if not path or path == "" then return end
    path = path:gsub("deleted_phrases%.tsv$", ".tinypy-blacklist-events.tsv")
    compact_event_log(path, kind, code, word, hits)
end

local function record_recovery(word, syllables, raw_code, threshold)
    local before = {}
    for key in pairs(store.map) do before[key] = true end
    local touched, recovered = store.record_commit_recovery(word, syllables, raw_code, threshold)
    if recovered > 0 then
        for key in pairs(before) do
            if store.map[key] == nil then
                local code, deleted_word = key:match("^([^\t]+)\t(.+)$")
                if code and deleted_word then
                    append_migration_event("R", code, deleted_word, 0)
                end
            end
        end
    end
    return touched, recovered
end

local RECENT_WINDOW_SEC = 8
local RECENT_MAX_CHARS = 4

local function candidate_code(cand, ctx)
    if cand and cand.preedit and cand.preedit ~= "" then
        local c = store.normalize_code(cand.preedit)
        if c ~= "" then return c end
    end
    if ctx and ctx.input and cand and cand.start and cand._end then
        local slice = ctx.input:sub(cand.start + 1, cand._end)
        local c = store.normalize_code(slice)
        if c ~= "" then return c end
    end
    if ctx and ctx.get_script_text then
        local ok, st = pcall(function() return ctx:get_script_text() end)
        if ok and type(st) == "string" then
            return store.normalize_code(st)
        end
    end
    return ""
end

local function extract_commit_syllables(ctx)
    if ctx and ctx.get_script_text then
        local ok, st = pcall(function() return ctx:get_script_text() end)
        if ok and type(st) == "string" and st ~= "" then
            local syls = store.split_syllables(st)
            if #syls > 0 then
                return syls
            end
        end
    end
    if ctx and ctx.input and ctx.input ~= "" then
        return store.split_syllables(ctx.input)
    end
    return {}
end

local function is_pure_cjk_or_non_ascii(text)
    if not text or text == "" then return false end
    for i = 1, #text do
        if string.byte(text, i) < 0x80 then
            return false
        end
    end
    return true
end

function M.init(env)
    local config = env.engine and env.engine.schema and env.engine.schema.config
    local custom_path = config and config:get_string("phrase_blacklist/path") or nil
    store.load(custom_path)
    env.delete_key = (config and config:get_string("phrase_blacklist/delete_key")) or "Control+Shift+Delete"
    local th = config and config:get_int("phrase_blacklist/recover_threshold") or nil
    env.recover_threshold = (th and th >= 1) and th or 2
    env._recent_singles = {}

    -- 用户重新打出之前删除过的多字词（全拼整词 / 分段组词 / 连续单字拼出）达到阈值时，自动解除隐藏
    local ctx = env.engine and env.engine.context
    if ctx and ctx.commit_notifier then
        env._commit_conn = ctx.commit_notifier:connect(function(c)
            local text = c:get_commit_text() or ""
            local raw_code = store.normalize_code(c.input or "")
            local syls = extract_commit_syllables(c)
            local char_len = store.utf8_len(text)
            local now = os.time()

            if char_len > 1 and raw_code ~= "" then
                env._recent_singles = {}
                record_recovery(text, syls, raw_code, env.recover_threshold)
                return
            end

            if char_len == 1 and raw_code ~= "" and is_pure_cjk_or_non_ascii(text) then
                local buf = env._recent_singles
                if #buf > 0 and (now - buf[#buf].ts) > RECENT_WINDOW_SEC then
                    buf = {}
                end
                table.insert(buf, { text = text, code = raw_code, ts = now })
                while #buf > RECENT_MAX_CHARS do
                    table.remove(buf, 1)
                end
                env._recent_singles = buf

                -- 检查末尾 2..4 个连续单字是否拼出了黑名单中的多字词
                local n = #buf
                for k = 2, n do
                    local start_idx = n - k + 1
                    local parts = {}
                    local combined_syls = {}
                    for i = start_idx, n do
                        table.insert(parts, buf[i].text)
                        table.insert(combined_syls, buf[i].code)
                    end
                    local assembled = table.concat(parts)
                    if store.has_word_deleted(assembled) then
                        local combined_raw = table.concat(combined_syls)
                        local touched = record_recovery(
                            assembled,
                            combined_syls,
                            combined_raw,
                            env.recover_threshold
                        )
                        if touched > 0 then
                            env._recent_singles = {}
                            break
                        end
                    end
                end
                return
            end

            -- 标点、英文或空提交打断连续单字窗口
            env._recent_singles = {}
        end)
    end
end

function M.fini(env)
    if env._commit_conn then
        pcall(function() env._commit_conn:disconnect() end)
        env._commit_conn = nil
    end
    env._recent_singles = {}
end

local function is_delete_key(key, target_repr)
    if key:repr() == target_repr then
        return true
    end
    if target_repr == "Control+Shift+Delete" then
        local ok, matched = pcall(function()
            return key:ctrl() and key:shift() and key.keycode == 0xFFFF
        end)
        if ok and matched then
            return true
        end
    end
    return false
end

function M.func(key, env)
    if key:release() then return kNoop end
    local ctx = env.engine and env.engine.context
    if not ctx or not ctx:has_menu() then return kNoop end

    -- 触屏键盘扩展（iOS 等没有右键/长按候选的外壳）：Control+Alt+1..9 删除当前页第 N 个候选。
    -- 先把高亮移到该候选，再走与 delete_key 完全相同的删除流程；该页没有第 N 个候选时不做任何事。
    local nth = nil
    if key:ctrl() and key:alt() and not key:shift() and key.keycode >= 0x31 and key.keycode <= 0x39 then
        nth = key.keycode - 0x30
    end
    if nth then
        local ok = pcall(function()
            local seg = ctx.composition:back()
            local page_size = (env.engine.schema and env.engine.schema.page_size) or 5
            if page_size < 1 then page_size = 5 end
            local page_start = math.floor(seg.selected_index / page_size) * page_size
            local target = page_start + nth - 1
            if nth > page_size or not seg:get_candidate_at(target) then
                error("no such candidate")
            end
            seg.selected_index = target
        end)
        if not ok then
            return kAccepted
        end
    elseif not is_delete_key(key, env.delete_key) then
        return kNoop
    end

    local cand = ctx:get_selected_candidate()
    if not cand or not cand.text then
        return kAccepted
    end

    -- 单字保护：永不删除单字
    if store.utf8_len(cand.text) <= 1 then
        return kAccepted
    end

    local code = candidate_code(cand, ctx)
    if code ~= "" then
        -- 1. 写入共享黑名单（可屏蔽系统内置词与用户词，并清零恢复计数）
        if store.add(code, cand.text) then
            append_migration_event("D", store.normalize_code(code), cand.text, 0)
        end
    end

    -- 2. 若底层 librime-lua 支持，同时从 userdb 降权/删除当前选中项
    if ctx.delete_current_selection then
        pcall(function() ctx:delete_current_selection() end)
    end

    -- 3. 立即刷新候选菜单，使该词当下消失
    if ctx.refresh_non_confirmed_composition then
        pcall(function() ctx:refresh_non_confirmed_composition() end)
    end
    return kAccepted
end

return M
