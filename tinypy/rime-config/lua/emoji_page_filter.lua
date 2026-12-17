-- Keep the first two visible candidates non-emoji, then allow one emoji.

local M = {}

local function next_codepoint(text, index)
    local first = string.byte(text, index)
    if not first then return nil, index end
    if first < 0x80 then return first, index + 1 end
    local width, value, minimum
    if first < 0xE0 then
        width, value, minimum = 2, first - 0xC0, 0x80
    elseif first < 0xF0 then
        width, value, minimum = 3, first - 0xE0, 0x800
    elseif first < 0xF8 then
        width, value, minimum = 4, first - 0xF0, 0x10000
    else
        return nil, index + 1
    end
    for offset = 1, width - 1 do
        local byte = string.byte(text, index + offset)
        if not byte or byte < 0x80 or byte >= 0xC0 then return nil, index + 1 end
        value = value * 0x40 + byte - 0x80
    end
    if value < minimum then return nil, index + width end
    return value, index + width
end

local function is_emoji(text)
    local index = 1
    while index <= #text do
        local codepoint
        codepoint, index = next_codepoint(text, index)
        if codepoint and (
            (codepoint >= 0x1F000 and codepoint <= 0x1FAFF)
            or (codepoint >= 0x2600 and codepoint <= 0x27BF)
            or (codepoint >= 0x2300 and codepoint <= 0x23FF)
            or (codepoint >= 0x2B00 and codepoint <= 0x2BFF)
            or codepoint == 0xFE0F -- Emoji presentation, including Ⓜ️ outside those ranges.
            or codepoint == 0x20E3 -- Keycap sequence without a presentation selector.
        ) then return true end
    end
    return false
end

function M.func(input, env)
    local prefix = {}
    local non_emoji_count = 0
    local first_page_done = false
    local page_size = 5
    local raw_len = 0
    if env and env.engine then
        if env.engine.schema and env.engine.schema.config then
            local configured = env.engine.schema.config:get_int("menu/page_size")
            if configured and configured > 0 then page_size = configured end
        end
        if env.engine.context and env.engine.context.input then
            raw_len = #env.engine.context.input
        end
    end

    local function flush()
        local words = {}
        local emojis = {}
        local has_full_word = false
        for _, cand in ipairs(prefix) do
            if not is_emoji(cand.text or "") then
                if raw_len > 0 and cand._end and cand._end == raw_len then
                    has_full_word = true
                end
                table.insert(words, cand)
            end
        end
        for _, cand in ipairs(prefix) do
            if is_emoji(cand.text or "") then
                local partial_emoji = has_full_word and raw_len > 0 and cand._end and cand._end < raw_len
                if not partial_emoji then
                    table.insert(emojis, cand)
                end
            end
        end
        local first_page = {}
        for index = 1, math.min(2, #words) do table.insert(first_page, words[index]) end
        if #emojis > 0 and #words >= 2 and #first_page < page_size then
            table.insert(first_page, emojis[1])
        end
        local next_word = math.min(2, #words) + 1
        while #first_page < page_size and next_word <= #words do
            table.insert(first_page, words[next_word])
            next_word = next_word + 1
        end
        local used = {}
        for _, cand in ipairs(first_page) do used[cand] = true end
        for _, cand in ipairs(first_page) do yield(cand) end
        for _, cand in ipairs(prefix) do
            if not used[cand] and (#words >= 2 or not is_emoji(cand.text or "")) then
                yield(cand)
            end
        end
        prefix = {}
        first_page_done = true
    end

    for cand in input:iter() do
        if first_page_done then
            yield(cand)
        else
            if not is_emoji(cand.text or "") then
                non_emoji_count = non_emoji_count + 1
            end
            table.insert(prefix, cand)
            if non_emoji_count >= page_size then
                flush()
            end
        end
    end
    if not first_page_done and #prefix > 0 then
        flush()
    end
end

M._is_emoji = is_emoji
return M
