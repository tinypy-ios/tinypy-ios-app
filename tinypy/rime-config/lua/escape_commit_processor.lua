-- RimeInput Esc 行为处理器（对齐原 TinyPY Windows 习惯）：
-- 已有已选中文段时，按 Esc 提交已选中文并丢弃剩余拼音；
-- 未选任何中文段时，交给 RIME 默认 Escape: cancel 全部取消。

local M = {}

local kAccepted = 1
local kNoop = 2

function M.func(key, env)
    if key:release() or key:repr() ~= "Escape" then
        return kNoop
    end
    local ctx = env.engine and env.engine.context
    if not ctx or not ctx:is_composing() then
        return kNoop
    end

    local comp = ctx.composition
    if not comp or comp:empty() then
        return kNoop
    end

    -- 仅当存在已确认/已选段（且后面仍有未选拼音）时，提交已选部分并丢弃剩余拼音
    local confirmed = {}
    local has_confirmed = false
    local has_unconfirmed = false

    local ok = pcall(function()
        local segs = comp:toSegmentation()
        local count = segs.size or #segs
        for i = 0, count - 1 do
            local seg = segs:get_at(i)
            if seg then
                local st = seg.status
                if st == "kSelected" or st == "kConfirmed" then
                    local cand = seg:get_selected_candidate()
                    if cand and cand.text then
                        table.insert(confirmed, cand.text)
                        has_confirmed = true
                    end
                else
                    has_unconfirmed = true
                end
            end
        end
    end)

    if ok and has_confirmed and has_unconfirmed and #confirmed > 0 then
        local text = table.concat(confirmed)
        ctx:clear()
        env.engine:commit_text(text)
        return kAccepted
    end

    return kNoop
end

return M
