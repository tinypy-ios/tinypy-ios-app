-- TinyPY 增量错音正字提醒过滤器（紧跟在雾凇 corrector 之后、english_hints 之前）
-- 避免魔改上游 corrector.lua，保持对雾凇拼音后续升级的零冲突兼容。

local M = {}

local CORRECTIONS = {
    ["she shi pin"] = { text = "奢侈品", comment = "奢侈(chǐ)品" },
    ["dai jin juan"] = { text = "代金券", comment = "代金券(quàn)" },
    ["ru chang juan"] = { text = "入场券", comment = "入场券(quàn)" },
    ["xiao fei juan"] = { text = "消费券", comment = "消费券(quàn)" },
    ["sheng fen zheng"] = { text = "身份证", comment = "身(shēn)份证" },
    ["nong ming gong"] = { text = "农民工", comment = "农民(mín)工" },
    ["zhong hua ming zu"] = { text = "中华民族", comment = "中华民(mín)族" },
    ["shao shu ming zu"] = { text = "少数民族", comment = "少数民(mín)族" },
    ["xin jia bi"] = { text = "性价比", comment = "性(xìng)价比" },
    ["mian ze shen ming"] = { text = "免责声明", comment = "免责声(shēng)明" },
}

function M.init(env)
    env.delimiter = " "
    local config = env.engine and env.engine.schema and env.engine.schema.config
    if config then
        local d = config:get_string("speller/delimiter")
        if d and #d > 0 and d:sub(1, 1) ~= " " then
            env.delimiter = d:sub(1, 1)
        end
    end
end

local function normalize_py(comment, delimiter)
    if not comment or comment == "" then return nil end
    local s = comment:match("^［(.-)］$") or comment
    if delimiter and delimiter ~= " " then
        s = s:gsub("%" .. delimiter, " ")
    end
    s = s:gsub("'", " "):gsub("%s+", " "):gsub("^%s+", ""):gsub("%s+$", "")
    if s == "" or not s:match("^[a-z ]+$") then return nil end
    return s
end

function M.func(input, env)
    for cand in input:iter() do
        local py = normalize_py(cand.comment, env.delimiter)
        if py then
            local rule = CORRECTIONS[py]
            if rule and cand.text == rule.text then
                local genuine = cand.get_genuine and cand:get_genuine() or cand
                genuine.comment = rule.comment
            end
        end
        yield(cand)
    end
end

M._corrections = CORRECTIONS
return M
