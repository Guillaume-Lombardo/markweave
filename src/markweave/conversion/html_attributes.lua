-- Keep self-contained HTML inert. The HTML writer emits known attribute names,
-- including event handlers and styles, as live HTML. Keep only a fixed set of
-- validated or data-prefixed attributes and record one aggregated warning.
local removed = false

local units = {
  [""] = true, px = true, cm = true, mm = true, ["in"] = true, em = true, ["%"] = true,
}

local function digits(value)
  return value:match("^%d+$") ~= nil
end

local function dimension(value)
  local number, unit = value:match("^(%d+%.?%d*)(%a*%%?)$")
  return number ~= nil and units[unit] == true
end

local function inert(_value)
  return true
end

-- The writer prefixes these non-HTML names with "data-".
local shared = { ["custom-style"] = inert, wrapper = inert }
local allowed = {
  Image = { width = dimension, height = dimension },
  CodeBlock = { startFrom = digits },
  Div = { ["entry-spacing"] = digits, ["line-spacing"] = digits },
}

local function retained(attributes, kind)
  local result, changed = {}, false
  local own = allowed[kind] or {}
  for key, value in pairs(attributes) do
    local check = own[key] or shared[key]
    if check and check(value) then
      result[key] = value
    else
      changed = true
    end
  end
  return result, changed
end

local function clean(element)
  local attributes, changed = retained(element.attributes, element.tag)
  if changed then
    element.attributes = attributes
    removed = true
    return element
  end
end

local function clean_parts(parts)
  for _, part in ipairs(parts) do
    local attributes, changed = retained(part.attributes, "")
    if changed then
      part.attributes = attributes
      removed = true
    end
  end
end

local function clean_rows(rows)
  for _, row in ipairs(rows) do
    clean_parts({ row })
    clean_parts(row.cells)
  end
end

local function clean_table(table)
  clean(table)
  clean_parts({ table.head, table.foot })
  clean_rows(table.head.rows)
  clean_rows(table.foot.rows)
  for _, body in ipairs(table.bodies) do
    local attributes, changed = retained(body.attr.attributes, "")
    if changed then
      body.attr.attributes = attributes
      removed = true
    end
    clean_rows(body.head)
    clean_rows(body.body)
  end
  return table
end

function Pandoc(document)
  -- The internal template inserts this variable verbatim into its stylesheet;
  -- only Pandoc's own highlighting styles may fill it, never document metadata.
  document.meta["highlighting-css"] = nil
  document = document:walk({
    Code = clean,
    CodeBlock = clean,
    Div = clean,
    Figure = clean,
    Header = clean,
    Image = clean,
    Link = clean,
    Span = clean,
    Table = clean_table,
  })
  if removed then
    local marker = io.open("html-attributes-removed", "w")
    if marker then
      marker:close()
    end
  end
  return document
end
