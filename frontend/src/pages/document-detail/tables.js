// The analysis prompt asks for [{ headers: [...], rows: [[...], ...] }].
// LLMs sometimes return a flat list of row objects instead, or rows as
// objects keyed by header, so accept those too. Returns
// [{ headers: string[], rows: any[][] }].
export function normaliseTables(parsed) {
  const list = Array.isArray(parsed) ? parsed : (parsed ? [parsed] : [])
  const isObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v)

  const toTable = (rows, headers = []) => {
    const cols = headers.length ? headers : (isObject(rows[0]) ? Object.keys(rows[0]) : [])
    return {
      headers: cols,
      rows: rows.map(r => Array.isArray(r) ? r : (isObject(r) ? cols.map(c => r[c]) : [r]))
    }
  }

  const tables = list
    .filter(t => isObject(t) && Array.isArray(t.rows))
    .map(t => toTable(t.rows, Array.isArray(t.headers) ? t.headers : []))
  if (!tables.length && list.length && list.every(r => isObject(r) && !('headers' in r))) tables.push(toTable(list))
  return tables.filter(t => t.rows.length)
}
