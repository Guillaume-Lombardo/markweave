-- Work on the validated CommonMark AST. Never load a target or emit raw markup.
local names = {fig = "Figure", tbl = "Table", eq = "Equation"}

local function label_kind(identifier)
  local kind = identifier:match("^([a-z]+):[A-Za-z0-9][A-Za-z0-9_-]*$")
  return names[kind] and kind or nil
end

local function labeled_span(inline, kind)
  return inline and inline.t == "Span" and inline.attributes.wrapper == "1"
    and label_kind(inline.identifier) == kind
end

local function is_label_space(span)
  return #span.content == 1 and span.content[1].t == "Space"
end

-- CommonMark reads a Pandoc-style table caption as a separate paragraph.
local function attach_table_captions(blocks)
  local result = pandoc.Blocks({})
  local index = 1
  while index <= #blocks do
    local block, caption = blocks[index], blocks[index + 1]
    local label = caption and caption.t == "Para" and caption.content[#caption.content]
    if block.t == "Table" and block.identifier == "" and #block.caption.long == 0
      and labeled_span(label, "tbl") and caption.content[1].t == "Str"
      and (caption.content[1].text == ":" or caption.content[1].text == "Table:")
      and caption.content[2].t == "Space" then
      caption.content:remove(#caption.content)
      caption.content:remove(1)
      caption.content:remove(1)
      if not is_label_space(label) then
        caption.content:extend(label.content)
      end
      block.identifier = label.identifier
      block.caption = pandoc.Caption({caption})
      index = index + 1
    end
    result:insert(block)
    index = index + 1
  end
  return result
end

function Pandoc(document)
  local counts = {fig = 0, tbl = 0, eq = 0}
  local labels = {}
  local function number(identifier, kind)
    if label_kind(identifier) ~= kind or labels[identifier] then
      return nil
    end
    counts[kind] = counts[kind] + 1
    local name = names[kind] .. " " .. counts[kind]
    labels[identifier] = name
    return name
  end

  local function number_equations(inlines)
    -- Pandoc groups display equations on consecutive source lines into one paragraph.
    for index = 1, #inlines, 3 do
      local math, label, separator = inlines[index], inlines[index + 1], inlines[index + 2]
      if math.t ~= "Math" or math.mathtype ~= "DisplayMath"
        or not labeled_span(label, "eq") or not is_label_space(label)
        or (separator and separator.t ~= "SoftBreak" and separator.t ~= "LineBreak") then
        return nil
      end
    end
    local result = pandoc.Blocks({})
    for index = 1, #inlines, 3 do
      local math, label = inlines[index], inlines[index + 1]
      local name = number(label.identifier, "eq")
      if name then
        result:insert(pandoc.Para({math}))
        result:insert(pandoc.Para({pandoc.Str(name)}))
      else
        result:insert(pandoc.Para({math, label}))
      end
    end
    return result
  end

  local function number_paragraph(block)
    local first = block.content[1]
    if #block.content == 1 and first.t == "Image" then
      local name = number(first.identifier, "fig")
      if name then
        local caption = pandoc.Inlines({pandoc.Str(name .. ":")})
        if #first.caption > 0 then
          caption:insert(pandoc.Space())
          caption:extend(first.caption)
        end
        if FORMAT == "pptx" then
          -- PowerPoint uses the image's inline caption for its picture placeholder.
          first.caption = caption
          block.content[1] = first
          return block
        end
        return pandoc.Figure({block}, pandoc.Caption({pandoc.Plain(caption)}))
      end
    elseif first and first.t == "Math" and first.mathtype == "DisplayMath" then
      return number_equations(block.content)
    end
  end

  document = document:walk({Blocks = attach_table_captions})
  document = document:walk({
    traverse = "topdown",
    Para = number_paragraph,
    Table = function(block)
      local first = block.caption.long[1]
      local name = first and (first.t == "Para" or first.t == "Plain")
        and number(block.identifier, "tbl")
      if name then
        first.content:insert(1, pandoc.Space())
        first.content:insert(1, pandoc.Str(name .. ":"))
        block.caption.long[1] = first
        return block
      end
    end,
  })

  local unresolved = false
  document = document:walk({
    Str = function(inline)
      local before, identifier, after =
        inline.text:match("^([^@]*)@([a-z]+:[A-Za-z0-9][A-Za-z0-9_-]*)(.*)$")
      if identifier and label_kind(identifier)
        and before:gsub("“", ""):gsub("‘", ""):match("^[%(%[]*$")
        and after:gsub("”", ""):gsub("’", ""):match("^[,.!?;:%)%]]*$") then
        local name = labels[identifier]
        if name then
          return pandoc.Str(before .. name .. after)
        end
        unresolved = true
      end
    end,
  })
  if unresolved then
    -- Fixed, content-free signal within Pandoc's private conversion workspace.
    local marker = io.open("unresolved-cross-references", "w")
    if marker then marker:close() end
  end
  return document
end
