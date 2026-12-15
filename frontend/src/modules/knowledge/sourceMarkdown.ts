// MinerU emits HTML tables. Fixed-length knowledge chunks can start or end inside a tag.
const markdownCode =
  /^ {0,3}(`{3,}|~{3,})[^\n]*(?:\n|$)[\s\S]*?(?:^ {0,3}\1[ \t]*(?:\n|$)|(?![\s\S]))|(`+)[^\n]*?\2/gm
const tableMarkup =
  /^[ \t]*<table\b[^>]*>[\s\S]*?<\/table\s*>|^[^\n]*<\/?(?:table|thead|tbody|tfoot|tr|td|th)\b[^>]*>[^\n]*/gim
const tableTag = /<\/?(?:table|thead|tbody|tfoot|tr|td|th)\b[^>]*>/i
const tableEnd = /<\/table\s*>/i
const completeRow = /<tr\b[^>]*>(?:(?!<tr\b|<\/?table\b)[\s\S])*?<\/tr\s*>/gi
const completeCell = /<(td|th)\b[^>]*>((?:(?!<\/?t[dh]\b)[\s\S])*?)<\/\1\s*>/gi

function repairTable(block: string): string {
  const firstTag = tableTag.exec(block)
  if (!firstTag) return block
  const end = tableEnd.exec(block)
  const startsTable = /^<table\b/i.test(firstTag[0])
  if (startsTable && end) return block

  const before = startsTable ? block.slice(0, firstTag.index).trimEnd() : ''
  const after = end ? block.slice(end.index + end[0].length).trimStart() : ''
  const clipped = block.slice(firstTag.index, end?.index)
  const rows = Array.from(clipped.matchAll(completeRow), ([row]) => row)
  if (rows.length) {
    return [before, '<table>' + rows.join('') + '</table>', after].filter(Boolean).join('\n\n')
  }
  const cells = Array.from(clipped.matchAll(completeCell), ([, , cell]) => cell?.trim()).filter(
    Boolean
  )
  const excerpt = cells.length ? cells.map((cell) => '- ' + cell).join('\n') : '表格片段已被截断。'
  return [before, excerpt, after].filter(Boolean).join('\n\n')
}

export function formatSourceMarkdown(content: string): string {
  let result = ''
  let offset = 0
  for (const code of content.matchAll(markdownCode)) {
    result += content.slice(offset, code.index).replace(tableMarkup, repairTable) + code[0]
    offset = code.index + code[0].length
  }
  return result + content.slice(offset).replace(tableMarkup, repairTable)
}
