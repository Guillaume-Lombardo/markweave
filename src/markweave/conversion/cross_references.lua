-- Work on the validated CommonMark AST. Never load a target or emit raw markup.
local names = {fig = "Figure", tbl = "Table", eq = "Equation"}

local function label_kind(identifier)
  local kind = identifier:match("^([a-z]+):[A-Za-z0-9][A-Za-z0-9_-]*$")
  return names[kind] and kind or nil
end

local function trailing_label(block, kind)
  if block and block.t == "Para" then
    local last = block.content[#block.content]
    if last and last.t == "Span" and last.attributes.wrapper == "1"
      and label_kind(last.identifier) == kind then
      return last.identifier
    end
  end
end

-- CommonMark reads a Pandoc-style table caption as a separate paragraph.
local function attach_table_captions(blocks)
  local result = pandoc.Blocks({})
  local index = 1
  while index <= #blocks do
    local block, caption = blocks[index], blocks[index + 1]
    local identifier = trailing_label(caption, "tbl")
    if block.t == "Table" and block.identifier == "" and #block.caption.long == 0
      and identifier and caption.content[1].t == "Str"
      and (caption.content[1].text == ":" or caption.content[1].text == "Table:")
      and caption.content[2].t == "Space" then
      caption.content:remove(#caption.content)
      caption.content:remove(1)
      caption.content:remove(1)
      block.identifier = identifier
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
    elseif #block.content == 2 and first.t == "Math"
      and first.mathtype == "DisplayMath" then
      local identifier = trailing_label(block, "eq")
      local name = identifier and number(identifier, "eq")
      if name then
        return {pandoc.Para({first}), pandoc.Para({pandoc.Str(name)})}
      end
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
        inline.text:match("^([%(%[]*)@([a-z]+:[A-Za-z0-9][A-Za-z0-9_-]*)([,.!?;:%)%]]*)$")
      if identifier and label_kind(identifier) then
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
