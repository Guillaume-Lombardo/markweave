-- Only restore fixed native formatting. The Markdown reader never enables raw HTML.
local constructors = {
  strong = pandoc.Strong,
  emphasis = pandoc.Emph,
  underline = pandoc.Underline,
  strikeout = pandoc.Strikeout,
  subscript = pandoc.Subscript,
  superscript = pandoc.Superscript,
}

local function generated_kind(span)
  if span.tag ~= 'Span' or span.identifier ~= '' or #span.classes ~= 1 then
    return nil
  end
  local kind = span.classes[1]:match('^markweave%-html%-(%a+)$')
  if #span.attributes == 0 or ((kind == 'code' or kind == 'keyboard')
      and #span.attributes == 1 and span.attributes.text ~= nil) then
    return kind
  end
end

local function restore_inline(span)
  local kind = generated_kind(span)
  if constructors[kind] then
    return constructors[kind](span.content)
  elseif kind == 'br' and #span.content == 0 then
    return pandoc.LineBreak()
  elseif kind == 'code' or kind == 'keyboard' then
    local hex = span.attributes.text
    if hex and #hex % 2 == 0 and not hex:find('[^0-9a-f]') then
      local literal = hex:gsub('..', function(byte)
        return string.char(tonumber(byte, 16))
      end)
      if utf8.len(literal) then
        return pandoc.Code(literal)
      end
    end
  elseif kind == 'highlight' then
    if FORMAT == 'pptx' then
      -- The pinned writer flattens spans. Preserve the boundaries in fixed
      -- runs so the PPTX adapter can apply DrawingML highlighting.
      local function boundary(edge)
        return pandoc.RawInline('openxml',
          '<a:r><a:rPr lang="x-markweave-html-' .. edge .. '"/><a:t/></a:r>')
      end
      local marked = pandoc.List{boundary('start')}
      marked:extend(span.content)
      marked:insert(boundary('end'))
      return marked
    end
    return pandoc.Span(span.content, pandoc.Attr('', {'mark'}))
  end
end

local function restore_paragraph_structure(content)
  local inlines, pending_break, changed = {}, nil, false
  for _, inline in ipairs(content) do
    if generated_kind(inline) == 'structure' and #inline.content == 0 then
      changed = true
    elseif inline.tag == 'SoftBreak' then
      pending_break = inline
    else
      if pending_break and #inlines > 0 then
        table.insert(inlines, pending_break)
      end
      pending_break = nil
      table.insert(inlines, inline)
    end
  end
  if changed then
    return inlines
  end
end

local function restore_rules(block)
  local blocks, inlines = {}, {}
  local restored = restore_paragraph_structure(block.content)
  for _, inline in ipairs(restored or block.content) do
    if generated_kind(inline) == 'hr' and #inline.content == 0 then
      if #inlines > 0 then
        table.insert(blocks, pandoc.Para(inlines))
        inlines = {}
      end
      if FORMAT == 'pptx' then
        -- The PPTX writer treats native HorizontalRule blocks as slide breaks.
        table.insert(blocks, pandoc.Para{pandoc.Str('──────────')})
      else
        table.insert(blocks, pandoc.HorizontalRule())
      end
    else
      table.insert(inlines, inline)
    end
  end
  if #blocks == 0 then
    if restored then
      if #restored == 0 then
        return {}
      end
      block.content = restored
      return block
    end
    return nil
  end
  if #inlines > 0 then
    table.insert(blocks, pandoc.Para(inlines))
  end
  return blocks
end

return {{ Span = restore_inline, Para = restore_rules, Plain = restore_rules }}
