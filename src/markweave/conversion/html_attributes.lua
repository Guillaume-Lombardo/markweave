-- Keep self-contained HTML inert. The HTML writer emits known attribute names,
-- including event handlers and styles, as live HTML. Keep only a fixed set of
-- validated or data-prefixed attributes and record one aggregated warning.
local removed = false

local units = {
  [""] = true, px = true, cm = true, mm = true, ["in"] = true, inch = true, em = true, ["%"] = true,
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

local function language(value)
  local primary, suffix = value:match("^([A-Za-z]+)([-A-Za-z0-9]*)$")
  if not primary or #primary > 8 then
    return false
  end
  if suffix ~= "" and suffix:sub(1, 1) ~= "-" then
    return false
  end
  for subtag in suffix:gmatch("%-([A-Za-z0-9]*)") do
    if #subtag == 0 or #subtag > 8 then
      return false
    end
  end
  return true
end

local function direction(value)
  local keyword = value:lower()
  return keyword == "ltr" or keyword == "rtl" or keyword == "auto"
end

local shared = {
  lang = language,
  dir = direction,
  -- The writer prefixes these non-HTML names with "data-".
  ["custom-style"] = inert,
  wrapper = inert,
}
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

local function clean_metadata(meta)
  -- Only the writer supplies highlighting CSS. The template owns the TOC ID
  -- and Pandoc must use matching, unprefixed section IDs and links.
  for _, key in ipairs({ "highlighting-css", "idprefix" }) do
    if meta[key] ~= nil then
      meta[key] = nil
      removed = true
    end
  end
  -- Template attribute slots do not escape quotes in metadata. Retain only
  -- validated plain text, including when Pandoc parsed a YAML scalar as an inline.
  for key, check in pairs({ lang = language, dir = direction }) do
    local value = meta[key]
    if value ~= nil then
      if pandoc.utils.type(value) == "Inlines" and #value == 1 and value[1].tag == "Str" then
        value = value[1].text
      end
      if type(value) == "string" and check(value) then
        meta[key] = value
      else
        meta[key] = nil
        removed = true
      end
    end
  end
end

function Pandoc(document)
  clean_metadata(document.meta)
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
