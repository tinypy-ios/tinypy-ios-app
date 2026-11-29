-- RimeInput 删词黑名单过滤器：过滤掉 deleted_phrases.tsv 中记录的「拼音 + 多字词」

local store = require("phrase_blacklist_store")
local M = {}

function M.init(env)
    local config = env.engine and env.engine.schema and env.engine.schema.config
    local custom_path = config and config:get_string("phrase_blacklist/path") or nil
    store.load(custom_path)
end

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
    return ""
end

function M.func(input, env)
    local ctx = env.engine and env.engine.context
    for cand in input:iter() do
        local text = cand.text or ""
        local blocked = false
        if store.utf8_len(text) > 1 then
            local code = candidate_code(cand, ctx)
            if code ~= "" and store.is_deleted(code, text) then
                blocked = true
            end
        end
        if not blocked then
            yield(cand)
        end
    end
end

return M
