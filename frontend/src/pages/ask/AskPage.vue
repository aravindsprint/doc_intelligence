<template>
  <div>
    <h1>Ask ERPNext</h1>
    <p class="di-ask-intro">
      Ask a plain-English question about your ERPNext data. Every question runs through a
      validated query — no raw SQL, nothing is ever changed without your explicit approval.
    </p>

    <div class="di-card">
      <div class="di-ask-row">
        <input
          v-model="question"
          class="di-input"
          placeholder="e.g. Show unpaid invoices older than 30 days"
          :disabled="asking"
          @keyup.enter="ask()"
        />
        <button class="di-btn primary" :disabled="asking || !question" @click="ask()">
          {{ asking ? 'Thinking…' : 'Ask' }}
        </button>
      </div>

      <div v-if="demoPrompts.length" class="di-demo-row">
        <button
          v-for="p in demoPrompts" :key="p"
          class="di-demo-chip" :disabled="asking"
          @click="ask(p)"
        >{{ p }}</button>
      </div>

      <div v-if="askError" class="di-error" style="margin-top:14px">{{ askError }}</div>
    </div>

    <!-- Result -->
    <div v-if="result" class="di-card" style="margin-top:14px">
      <div v-if="result.note && result.action !== 'metric'" class="di-ask-note">{{ result.note }}</div>

      <!-- unsupported -->
      <div v-if="result.action === 'unsupported'" class="di-empty">
        I can't answer that with the data available here.
      </div>

      <!-- count -->
      <div v-else-if="result.action === 'count'" class="di-count-box">
        <div class="di-count-num">{{ result.total }}</div>
        <div class="di-count-label">{{ result.doctype }}</div>
      </div>

      <!-- metric (leads by date, receivable/payable, revenue/expenses/profit) -->
      <div v-else-if="result.action === 'metric'">
        <div class="di-count-box">
          <div class="di-metric-title">{{ result.title }}</div>
          <div class="di-count-num" :class="{ negative: result.value < 0 }">{{ formatValue(result) }}</div>
          <div class="di-count-label">{{ result.subtitle || result.period_label }}</div>
        </div>
        <div v-for="(sec, si) in result.sections" :key="si" class="di-metric-section">
          <h3>{{ sec.title }}</h3>
          <div class="di-table-wrap">
            <table class="di-item-table">
              <thead>
                <tr><th v-for="c in sec.columns" :key="c.key" :class="{ num: isNumeric(c) }">{{ c.label }}</th></tr>
              </thead>
              <tbody>
                <tr v-for="(row, ri) in sec.rows" :key="ri">
                  <td v-for="c in sec.columns" :key="c.key" :class="{ num: isNumeric(c) }">
                    <a v-if="c.type === 'link' && row[c.key] && (c.doctype || row[c.doctype_key])"
                       :href="`/app/${slug(c.doctype || row[c.doctype_key])}/${encodeURIComponent(row[c.key])}`"
                       target="_blank">{{ row[c.key] }}</a>
                    <template v-else>{{ formatCell(c, row[c.key], result.currency) }}</template>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
        <div v-if="result.note" class="di-ask-note" style="margin-top:12px;margin-bottom:0">{{ result.note }}</div>
      </div>

      <!-- create_draft -->
      <div v-else-if="result.action === 'create_draft'">
        <h3>Proposed new {{ result.doctype }} — nothing has been created yet</h3>
        <table class="di-item-table" v-if="Object.keys(result.values || {}).length">
          <tbody>
            <tr v-for="(v, k) in result.values" :key="k">
              <td style="font-weight:600;width:35%">{{ k }}</td>
              <td>{{ v }}</td>
            </tr>
          </tbody>
        </table>
        <p v-else class="di-ask-note">No fields were filled in — you'll be able to complete the form after creating.</p>
        <div v-if="createError" class="di-error" style="margin-top:10px">{{ createError }}</div>
        <div class="di-ask-row" style="margin-top:10px">
          <button class="di-btn primary" :disabled="creating" @click="approveCreate">
            {{ creating ? 'Creating…' : 'Approve & Create' }}
          </button>
          <button class="di-btn secondary" :disabled="creating" @click="result = null">Cancel</button>
        </div>
      </div>

      <!-- list / get -->
      <div v-else>
        <div v-if="!result.rows || !result.rows.length" class="di-empty">
          No matching {{ result.doctype }} records.
        </div>
        <template v-else>
          <div class="di-ask-note">{{ result.count }} result{{ result.count === 1 ? '' : 's' }}</div>
          <div class="di-table-wrap">
            <table class="di-item-table">
              <thead>
                <tr><th v-for="f in result.fields" :key="f">{{ f }}</th></tr>
              </thead>
              <tbody>
                <tr v-for="(row, i) in result.rows" :key="i">
                  <td v-for="f in result.fields" :key="f">
                    <a v-if="f === 'name'" :href="`/app/${slug(result.doctype)}/${encodeURIComponent(row[f])}`" target="_blank">{{ row[f] }}</a>
                    <template v-else>{{ row[f] ?? '' }}</template>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import * as api from '@/api/frappe'

const question = ref('')
const demoPrompts = ref([])
const asking = ref(false)
const askError = ref('')
const result = ref(null)

const creating = ref(false)
const createError = ref('')

function slug(doctype) {
  return doctype.toLowerCase().replace(/ /g, '-')
}

function formatMoney(value, currency) {
  const n = Number(value || 0)
  if (!currency) return n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  try {
    return new Intl.NumberFormat(undefined, { style: 'currency', currency }).format(n)
  } catch {
    return `${currency} ${n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
  }
}

function formatValue(res) {
  return res.value_type === 'currency' ? formatMoney(res.value, res.currency) : Number(res.value || 0).toLocaleString()
}

function isNumeric(col) {
  return ['currency', 'percent', 'int'].includes(col.type)
}

function formatCell(col, value, currency) {
  if (value === null || value === undefined || value === '') return ''
  switch (col.type) {
    case 'currency': return formatMoney(value, currency)
    case 'percent': return `${Number(value).toFixed(1)}%`
    case 'int': return Number(value).toLocaleString()
    case 'date': return new Date(`${String(value).slice(0, 10)}T00:00:00`).toLocaleDateString()
    case 'datetime': return new Date(String(value).replace(' ', 'T')).toLocaleString()
    default: return String(value)
  }
}

onMounted(async () => {
  try {
    demoPrompts.value = await api.copilotDemoPrompts() || []
  } catch { /* non-critical — just skip the demo chips */ }
})

async function ask(text) {
  const q = (text ?? question.value).trim()
  if (!q || asking.value) return
  question.value = q
  asking.value = true
  askError.value = ''
  createError.value = ''
  result.value = null
  try {
    result.value = await api.copilotAsk(q)
  } catch (err) {
    askError.value = err.message
  } finally {
    asking.value = false
  }
}

async function approveCreate() {
  if (!result.value || result.value.action !== 'create_draft') return
  creating.value = true
  createError.value = ''
  try {
    const created = await api.copilotConfirmCreate(result.value.doctype, result.value.values)
    window.open(`/app/${slug(created.doctype)}/${encodeURIComponent(created.name)}`, '_blank')
    result.value = null
    question.value = ''
  } catch (err) {
    createError.value = err.message
  } finally {
    creating.value = false
  }
}
</script>

<style scoped>
h1 { font-size: 22px; margin: 0 0 6px; color: var(--di-navy); }
.di-ask-intro { color: var(--di-muted); font-size: 13px; margin: 0 0 16px; max-width: 640px; }
.di-ask-row { display: flex; gap: 8px; }
.di-demo-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 12px; }
.di-demo-chip {
  border: 1px solid var(--di-border); background: #fff; color: var(--di-text);
  border-radius: 14px; padding: 5px 12px; font-size: 12px; cursor: pointer;
}
.di-demo-chip:hover:not(:disabled) { border-color: var(--di-blue); color: var(--di-blue); }
.di-demo-chip:disabled { opacity: .5; cursor: not-allowed; }
.di-ask-note { color: var(--di-muted); font-size: 12px; margin-bottom: 10px; }
h3 { font-size: 14px; margin: 0 0 12px; color: var(--di-navy); }

.di-count-box { text-align: center; padding: 24px; }
.di-count-num { font-size: 40px; font-weight: 700; color: var(--di-blue); }
.di-count-label { color: var(--di-muted); }
.di-count-num.negative { color: #dc2626; }
.di-metric-title { color: var(--di-muted); font-size: 12px; text-transform: uppercase; letter-spacing: .04em; }
.di-metric-section { margin-top: 18px; }
.di-item-table th.num, .di-item-table td.num { text-align: right; }

.di-table-wrap { overflow-x: auto; }
.di-item-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.di-item-table th, .di-item-table td { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--di-border); white-space: nowrap; }
</style>
