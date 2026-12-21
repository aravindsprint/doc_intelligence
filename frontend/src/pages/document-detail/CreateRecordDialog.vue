<template>
  <div class="di-modal-backdrop" @click.self="close">
    <div ref="modalEl" class="di-modal di-card di-modal-wide">
      <h2>Create ERPNext Record</h2>
      <div v-if="error" class="di-error">{{ error }}</div>

      <!-- Step 1: choose target -->
      <template v-if="step === 1">
        <label class="di-label">What do you want to create from this document?</label>
        <select v-model="target" class="di-select">
          <optgroup label="Entities">
            <option v-for="t in entityTypes" :key="t" :value="t">{{ t }}</option>
          </optgroup>
          <optgroup label="Transactions">
            <option value="Purchase Invoice">Purchase Invoice</option>
            <option v-for="t in txnTypes" :key="t" :value="t">{{ t }}</option>
          </optgroup>
        </select>
        <div class="di-modal-actions">
          <button class="di-btn secondary" @click="close">Cancel</button>
          <button class="di-btn primary" :disabled="extracting" @click="extract">
            {{ extracting ? 'Asking AI…' : 'Extract with AI' }}
          </button>
        </div>
      </template>

      <!-- Step 2: review + confirm -->
      <template v-else-if="step === 2">
        <div v-if="matchedNotice" class="di-notice">{{ matchedNotice }}</div>

        <!-- Purchase Invoice: financial validation + supplier ambiguity + duplicate warnings -->
        <template v-if="mode === 'pi'">
          <div v-if="piValidation" class="di-risk-banner" :class="piValidation.risk_level === 'HIGH' ? 'risk-high' : 'risk-low'">
            <strong>{{ piValidation.risk_level === 'HIGH' ? '⚠ Totals don\'t match' : '✓ Totals check out' }}</strong>
            <div class="di-risk-detail">
              AI-reported total: {{ header.currency }} {{ piValidation.detected_grand_total }} ·
              Recalculated from line items: {{ header.currency }} {{ piValidation.calculated_grand_total }}
              <span v-if="piValidation.risk_level === 'HIGH'"> · Mismatch: {{ header.currency }} {{ piValidation.mismatch_amount }}</span>
            </div>
            <div v-if="piValidation.risk_level === 'HIGH'" class="di-risk-detail">
              Double-check the line items and tax amount below before creating this invoice.
            </div>
          </div>

          <div v-if="supplierMultipleMatches" class="di-risk-banner risk-high">
            <strong>⚠ Multiple similar suppliers found</strong>
            <div class="di-risk-detail">
              Couldn't confidently auto-match "{{ header.supplier_name }}" to one existing supplier —
              please pick the correct one below or confirm a new supplier should be created.
            </div>
          </div>
          <div v-else-if="supplierMatchConfidence && supplierMatchConfidence < 100 && header.matched_supplier" class="di-risk-banner risk-low">
            <div class="di-risk-detail">Matched by similarity ({{ supplierMatchConfidence }}% confidence) — verify this is correct.</div>
          </div>

          <div v-if="header.suggestion && !header.matched_supplier" class="di-risk-banner risk-high">
            <div class="di-risk-detail">⚠ A similar supplier already exists: <strong>{{ header.suggestion }}</strong>. If it's the same company, enter that name in the Supplier field; otherwise a new supplier will be created.</div>
          </div>

          <div v-for="(w, wi) in piWarnings" :key="'w' + wi" class="di-risk-banner risk-high">
            <div class="di-risk-detail">{{ w }}</div>
          </div>

          <div v-if="piDuplicate" class="di-risk-banner risk-high">
            <strong>⚠ Possible duplicate invoice</strong>
            <div class="di-risk-detail">
              Bill No "{{ header.bill_no }}" already exists as <strong>{{ piDuplicate.name }}</strong>
              (Supplier: {{ piDuplicate.supplier }}, Total: {{ piDuplicate.grand_total }}).
            </div>
            <label class="di-checkbox-row" style="margin-top:8px">
              <input type="checkbox" v-model="confirmDuplicate" />
              Create anyway — I've verified this is not a duplicate
            </label>
          </div>
        </template>

        <!-- Transaction: financial validation + party ambiguity + duplicate warnings -->
        <template v-if="mode === 'txn'">
          <div v-if="txnValidation" class="di-risk-banner" :class="txnValidation.risk_level === 'HIGH' ? 'risk-high' : 'risk-low'">
            <strong>{{ txnValidation.risk_level === 'HIGH' ? '⚠ Totals don\'t match' : '✓ Totals check out' }}</strong>
            <div class="di-risk-detail">
              AI-reported total: {{ header.currency }} {{ txnValidation.detected_grand_total }} ·
              Recalculated from line items: {{ header.currency }} {{ txnValidation.calculated_grand_total }}
              <span v-if="txnValidation.risk_level === 'HIGH'"> · Mismatch: {{ header.currency }} {{ txnValidation.mismatch_amount }}</span>
            </div>
            <div v-if="txnValidation.risk_level === 'HIGH'" class="di-risk-detail">
              Double-check the line items below before creating this {{ target }}.
            </div>
          </div>

          <div v-if="header.suggestion && !header.matched_party" class="di-risk-banner risk-high">
            <div class="di-risk-detail">⚠ A similar {{ (header.party_type || 'party').toLowerCase() }} already exists: <strong>{{ header.suggestion }}</strong>. If it's the same company, enter that name in the {{ header.party_type }} field; otherwise a new one will be created.</div>
          </div>

          <div v-for="(w, wi) in piWarnings" :key="'tw' + wi" class="di-risk-banner risk-high">
            <div class="di-risk-detail">{{ w }}</div>
          </div>

          <div v-if="partyMultipleMatches" class="di-risk-banner risk-high">
            <strong>⚠ Multiple similar {{ header.party_type }}s found</strong>
            <div class="di-risk-detail">
              Couldn't confidently auto-match "{{ header.party_name }}" to one existing {{ header.party_type }} —
              please pick the correct one below or confirm a new one should be created.
            </div>
          </div>
          <div v-else-if="partyMatchConfidence && partyMatchConfidence < 100 && header.matched_party" class="di-risk-banner risk-low">
            <div class="di-risk-detail">Matched by similarity ({{ partyMatchConfidence }}% confidence) — verify this is correct.</div>
          </div>

          <div v-if="txnDuplicate" class="di-risk-banner risk-high">
            <strong>⚠ Possible duplicate {{ target }}</strong>
            <div class="di-risk-detail">
              A {{ target }} for this {{ header.party_type }} on this date already exists as <strong>{{ txnDuplicate.name }}</strong>.
            </div>
            <label class="di-checkbox-row" style="margin-top:8px">
              <input type="checkbox" v-model="confirmDuplicate" />
              Create anyway — I've verified this is not a duplicate
            </label>
          </div>
        </template>

        <!-- Entity, many records found: review table -->
        <template v-if="mode === 'entity-bulk'">
          <div class="di-notice">
            Found {{ bulkRows.length }} {{ target }} records in this document. Untick any you don't want, then create them together.
          </div>
          <div v-if="bulkExistingCount" class="di-risk-banner risk-high">
            <div class="di-risk-detail">
              {{ bulkExistingCount }} look like they already exist in ERPNext and have been unticked — tick them again if they're really new.
            </div>
          </div>

          <div v-if="bulkLinkColumns.length" class="di-bulk-fill">
            <div v-for="col in bulkLinkColumns" :key="col" class="di-bulk-fill-row">
              <label class="di-label">{{ prettyLabel(col) }} for all ticked rows</label>
              <div class="di-bulk-fill-ctrl">
                <LinkField v-model="bulkFill[col]" :doctype="linkDoctypeFor(col)" :placeholder="`Search ${linkDoctypeFor(col)}`" />
                <button class="di-btn secondary" :disabled="!bulkFill[col]" @click="applyBulkFill(col)">Apply</button>
              </div>
            </div>
          </div>

          <div class="di-bulk-wrap">
            <table class="di-item-table">
              <thead>
                <tr>
                  <th><input type="checkbox" :checked="allSelected" @change="toggleAll($event.target.checked)" /></th>
                  <th v-for="col in bulkColumns" :key="col">{{ prettyLabel(col) }}</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(row, i) in bulkRows" :key="i" :class="{ 'di-row-off': !row.selected }">
                  <td><input type="checkbox" v-model="row.selected" /></td>
                  <td v-for="col in bulkColumns" :key="col"><input v-model="row.values[col]" class="di-input" /></td>
                  <td class="di-row-flag">
                    <span v-if="row.matched" class="di-flag" :title="`Similar to existing ${row.matched}`">exists</span>
                    <span v-else-if="row.match_multiple" class="di-flag" title="Several similar records exist">similar</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <p class="di-hint">Other fields the AI found (description, HSN, etc.) are created too — open each record afterwards to fine-tune.</p>
        </template>

        <!-- Entity: generic key/value form -->
        <template v-else-if="mode === 'entity'">
          <div v-if="entityMultipleMatches" class="di-risk-banner risk-high">
            <strong>⚠ Multiple similar {{ target }} records found</strong>
            <div class="di-risk-detail">
              Couldn't confidently tell which existing {{ target }} this might be — check the search field below before creating a new one.
            </div>
          </div>
          <div v-else-if="entityMatchConfidence && entityMatchConfidence < 100 && entityMatched" class="di-risk-banner risk-low">
            <div class="di-risk-detail">Similar existing {{ target }} found ({{ entityMatchConfidence }}% confidence) — verify this isn't a duplicate.</div>
          </div>

          <div class="di-form-grid">
            <div v-for="(val, key) in fields" :key="key">
              <label class="di-label">{{ prettyLabel(key) }}</label>
              <LinkField
                v-if="linkDoctypeFor(key)"
                v-model="fields[key]"
                :doctype="linkDoctypeFor(key)"
                :placeholder="`Search ${linkDoctypeFor(key)}`"
              />
              <input v-else v-model="fields[key]" class="di-input" />
            </div>
          </div>
          <p v-if="primaryFieldKey && fields[primaryFieldKey]" class="di-hint">
            Picking a search result above is just to help you spot a duplicate — Create will still make a new {{ target }} record. Adjust the name if you don't want one.
          </p>
        </template>

        <!-- Transaction / Purchase Invoice: header + items -->
        <template v-else-if="mode === 'pi' || mode === 'txn'">
          <div class="di-form-grid">
            <div v-if="mode === 'pi'">
              <label class="di-label">Supplier {{ partyState(header.matched_supplier, header.supplier_name) }}</label>
              <LinkField
                v-model="header.supplier_name"
                doctype="Supplier"
                placeholder="Search or type a new supplier name"
                @select="(r) => { header.matched_supplier = r.value }"
                @update:modelValue="() => { header.matched_supplier = null }"
              />
            </div>
            <div v-else-if="header.party_type">
              <label class="di-label">{{ header.party_type }} {{ partyState(header.matched_party, header.party_name) }}</label>
              <LinkField
                v-model="header.party_name"
                :doctype="header.party_type"
                :placeholder="`Search or type a new ${header.party_type || 'party'} name`"
                @select="(r) => { header.matched_party = r.value }"
                @update:modelValue="() => { header.matched_party = null }"
              />
            </div>
            <div>
              <label class="di-label">Company</label>
              <select v-model="header.company" class="di-select">
                <option v-for="c in companies" :key="c.name" :value="c.name">{{ c.name }}</option>
              </select>
            </div>
            <div>
              <label class="di-label">{{ mode === 'pi' ? 'Bill No' : 'Transaction Date' }}</label>
              <input v-if="mode === 'pi'" v-model="header.bill_no" class="di-input" />
              <input v-else v-model="header.transaction_date" type="date" class="di-input" />
            </div>
            <div>
              <label class="di-label">{{ mode === 'pi' ? 'Bill Date' : 'Valid Till / Required By' }}</label>
              <input v-if="mode === 'pi'" v-model="header.bill_date" type="date" class="di-input" />
              <input v-else v-model="header.valid_till" type="date" class="di-input" />
            </div>
            <div>
              <label class="di-label">Currency</label>
              <input v-model="header.currency" class="di-input" />
            </div>
          </div>

          <label class="di-label" style="margin-top:14px">Line items</label>
          <table class="di-item-table">
            <thead><tr><th>Item</th><th>Qty</th><th>Rate</th><th>UOM</th><th v-if="showStock" title="Track this item in inventory">Stock</th><th></th></tr></thead>
            <tbody>
              <tr v-for="(it, i) in items" :key="i">
                <td>
                  <input v-model="it.item_name" class="di-input" @input="it.item_code = null; it.status = 'new'; it.stock_locked = 0" />
                  <div v-if="mode === 'pi' || mode === 'txn'" class="di-item-status" :class="it.status === 'matched' ? 'ok' : 'new'">
                    {{ it.status === 'matched' ? `✓ Item ${it.item_code}` : 'New item will be created' }}
                  </div>
                </td>
                <td><input v-model.number="it.qty" type="number" class="di-input" /></td>
                <td><input v-model.number="it.rate" type="number" class="di-input" /></td>
                <td><input v-model="it.uom" class="di-input" /></td>
                <td v-if="showStock" class="di-stock-cell">
                  <input type="checkbox" :checked="!!it.is_stock_item" :disabled="!!it.stock_locked"
                         :title="it.stock_locked ? 'Existing item: its stock setting is kept' : 'Tick to track this new item in inventory'"
                         @change="it.is_stock_item = $event.target.checked ? 1 : 0" />
                </td>
                <td><button class="di-btn secondary" @click="items.splice(i,1)">✕</button></td>
              </tr>
            </tbody>
          </table>
          <button class="di-btn secondary" style="margin-top:8px" @click="items.push({ item_name:'', qty:1, rate:0, uom:'Nos', is_stock_item: newLineStockDefault, stock_locked: 0 })">+ Add line</button>

          <div v-if="showStock && hasStockLines" class="di-stock-box">
            <label v-if="mode === 'pi'" class="di-checkbox-row">
              <input type="checkbox" v-model="updateStock" />
              Update Stock: receive the Stock lines into the warehouse when this invoice is submitted
            </label>
            <div v-if="mode !== 'pi' || updateStock">
              <label class="di-label">{{ warehouseLabel }}</label>
              <select v-model="warehouse" class="di-input">
                <option v-for="w in warehouses" :key="w.name" :value="w.name">{{ w.name }}</option>
              </select>
            </div>
          </div>

          <div v-if="mode === 'pi' || (mode === 'txn' && target !== 'Material Request')" class="di-pi-totals">
            <div><span>Net total</span><span>{{ fmtMoney(piNetTotal) }}</span></div>
            <div v-if="piTax.amount || piTax.rate">
              <span>
                {{ piTax.description || 'Tax' }}
                <small v-if="piTax.account">posts to {{ piTax.account }}</small>
                <small v-else class="warn">no tax account found — will be skipped</small>
              </span>
              <input v-model.number="piTax.amount" type="number" class="di-input di-tax-input" @input="piTax.rate = 0" />
            </div>
            <div class="grand"><span>Grand total</span><span>{{ fmtMoney(piNetTotal + (piTax.account ? Number(piTax.amount || 0) : 0)) }}</span></div>
          </div>
        </template>

        <div class="di-modal-actions">
          <button class="di-btn secondary" @click="step = 1">Back</button>
          <button v-if="mode === 'entity-bulk'" class="di-btn primary" :disabled="creating || !selectedCount" @click="createBulk">
            {{ creating ? 'Creating…' : `Create ${selectedCount} ${target}${selectedCount === 1 ? '' : 's'}` }}
          </button>
          <button v-else class="di-btn primary" :disabled="creating || ((mode === 'pi' || mode === 'txn') && ((mode === 'pi' ? piDuplicate : txnDuplicate) && !confirmDuplicate))" @click="createRecord">
            {{ creating ? 'Creating…' : 'Create' }}
          </button>
        </div>
      </template>

      <!-- Step 3: done (bulk) -->
      <template v-else-if="bulkResult">
        <div class="di-success">
          <div class="di-success-icon">✓</div>
          <div>Created <strong>{{ bulkResult.created.length }}</strong> {{ bulkResult.doctype }} record{{ bulkResult.created.length === 1 ? '' : 's' }}</div>
        </div>
        <div v-if="bulkResult.failed.length" class="di-risk-banner risk-high">
          <strong>{{ bulkResult.failed.length }} could not be created</strong>
          <ul class="di-fail-list">
            <li v-for="(f, i) in bulkResult.failed" :key="i"><strong>{{ f.label }}</strong> — {{ f.error }}</li>
          </ul>
        </div>
        <div class="di-modal-actions">
          <button v-if="bulkResult.failed.length" class="di-btn secondary" @click="step = 2">Back to list</button>
          <button class="di-btn secondary" @click="close">Close</button>
        </div>
      </template>

      <!-- Step 3: done -->
      <template v-else>
        <div class="di-success">
          <div class="di-success-icon">✓</div>
          <div>Created <strong>{{ created.name }}</strong> ({{ created.doctype }})</div>
          <div v-if="created.grand_total !== undefined" class="di-created-extra">
            Draft total {{ fmtMoney(created.grand_total) }}
            <template v-if="created.created && created.created.supplier"> · new supplier {{ created.created.supplier }}</template>
            <template v-if="created.created && created.created.items && created.created.items.length"> · {{ created.created.items.length }} new item(s)</template>
            <template v-if="created.update_stock && created.warehouse"> · stock lines go into {{ created.warehouse }} when submitted</template>
          </div>
          <div v-for="(w, wi) in (created.warnings || [])" :key="'cw' + wi" class="di-risk-banner risk-high" style="margin-top:8px">
            <div class="di-risk-detail">{{ w }}</div>
          </div>
        </div>
        <div class="di-modal-actions">
          <button class="di-btn secondary" @click="close">Close</button>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, nextTick } from 'vue'
import * as api from '@/api/frappe'
import { getList } from '@/api/frappe'
import LinkField from '@/components/LinkField.vue'

const props = defineProps({ docName: { type: String, required: true } })
const emit = defineEmits(['close', 'created'])

const entityTypes = ['Item', 'Supplier', 'Customer', 'Employee', 'Address', 'Contact', 'Warehouse']
const txnTypes = ['Quotation', 'Sales Order', 'Purchase Order', 'Material Request']

const LINK_FIELD_MAP = {
  Item: { item_group: 'Item Group', stock_uom: 'UOM', brand: 'Brand', hsn_code: 'GST HSN Code' },
  Supplier: { supplier_group: 'Supplier Group', country: 'Country' },
  Customer: { customer_group: 'Customer Group', territory: 'Territory', country: 'Country' },
  Employee: { department: 'Department', designation: 'Designation' },
  Address: { country: 'Country' },
  Contact: {},
  Warehouse: { warehouse_type: 'Warehouse Type' },
}

const PRIMARY_FIELD_KEY = {
  Item: 'item_name', Supplier: 'supplier_name', Customer: 'customer_name',
  Employee: 'employee_name', Warehouse: 'warehouse_name',
}

function linkDoctypeFor(key) {
  if (LINK_FIELD_MAP[target.value]?.[key]) return LINK_FIELD_MAP[target.value][key]
  if (key === PRIMARY_FIELD_KEY[target.value]) return target.value
  return null
}

const primaryFieldKey = computed(() => PRIMARY_FIELD_KEY[target.value] || null)

// Columns shown in the multi-record review table (all extracted fields are still sent on create)
const BULK_COLUMNS = {
  Item: ['item_name', 'item_group', 'stock_uom', 'standard_rate'],
  Supplier: ['supplier_name', 'supplier_group', 'tax_id'],
  Customer: ['customer_name', 'customer_group', 'tax_id'],
  Employee: ['employee_name', 'designation', 'department'],
  Address: ['address_title', 'address_line1', 'city'],
  Contact: ['first_name', 'last_name', 'email_id'],
  Warehouse: ['warehouse_name', 'city'],
}
const bulkRows = ref([])
const bulkFill = ref({})
const bulkResult = ref(null)
const bulkColumns = computed(() => BULK_COLUMNS[target.value] || [])
const bulkLinkColumns = computed(() =>
  bulkColumns.value.filter(c => c !== primaryFieldKey.value && LINK_FIELD_MAP[target.value]?.[c]))
const selectedCount = computed(() => bulkRows.value.filter(r => r.selected).length)
const allSelected = computed(() => bulkRows.value.length > 0 && selectedCount.value === bulkRows.value.length)
const bulkExistingCount = computed(() => bulkRows.value.filter(r => r.matched).length)

function toggleAll(on) { bulkRows.value.forEach(r => { r.selected = on }) }
function applyBulkFill(col) {
  bulkRows.value.forEach(r => { if (r.selected) r.values[col] = bulkFill.value[col] })
}

const step = ref(1)
const target = ref('Item')
const mode = ref('entity')
const extracting = ref(false)
const creating = ref(false)
const error = ref('')
const matchedNotice = ref('')

const fields = ref({})
const header = ref({})
const items = ref([])
const companies = ref([])
const created = ref(null)

const piValidation = ref(null)
const piDuplicate = ref(null)
const supplierMatchConfidence = ref(null)
const piTax = ref({ amount: 0, rate: 0, description: '', account: null })
const piSeries = ref(null)
const piWarnings = ref([])
const updateStock = ref(false)
const warehouse = ref('')
const warehouses = ref([])
const newLineStockDefault = ref(0)
const showStock = computed(() => mode.value === 'pi' || (mode.value === 'txn' && target.value !== 'Quotation'))
const hasStockLines = computed(() => items.value.some(i => i.is_stock_item))
const warehouseLabel = computed(() => mode.value === 'pi' || target.value === 'Purchase Order' ? 'Receive stock into warehouse'
  : target.value === 'Sales Order' ? 'Deliver stock from warehouse' : 'Warehouse')
async function loadWarehouses(company, preferred) {
  warehouse.value = preferred || ''
  try {
    warehouses.value = await getList('Warehouse', {
      filters: [['company', '=', company], ['is_group', '=', 0], ['disabled', '=', 0]], fields: ['name'], limit: 500 })
  } catch { warehouses.value = preferred ? [{ name: preferred }] : [] }
  if (!warehouse.value && warehouses.value.length) warehouse.value = warehouses.value[0].name
}
const piNetTotal = computed(() => items.value.reduce((t, it) => t + Number(it.qty || 0) * Number(it.rate || 0), 0))
function fmtMoney(v) {
  const cur = header.value.currency
  try { return new Intl.NumberFormat(undefined, { style: 'currency', currency: cur }).format(Number(v || 0)) }
  catch { return `${cur || ''} ${Number(v || 0).toFixed(2)}` }
}
const supplierMultipleMatches = ref(false)
const confirmDuplicate = ref(false)

const entityMatched = ref(null)
const entityMatchConfidence = ref(null)
const entityMultipleMatches = ref(false)

const txnValidation = ref(null)
const txnDuplicate = ref(null)
const partyMatchConfidence = ref(null)
const partyMultipleMatches = ref(false)

function close() { emit('close') }

function partyState(matched, name) {
  if (matched) return '(matched)'
  return (name || '').trim() ? '(new — will be created)' : '(enter the name)'
}

// The dialog scrolls, and errors and warnings sit at its top while the
// Create button is at the bottom: bring them into view.
const modalEl = ref(null)
function scrollToTop() { nextTick(() => { if (modalEl.value) modalEl.value.scrollTop = 0 }) }
watch(error, (msg) => { if (msg) scrollToTop() })
watch(step, scrollToTop)

function prettyLabel(key) {
  return key.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())
}

async function loadCompanies() {
  if (companies.value.length) return
  try {
    companies.value = await getList('Company', { fields: ['name'], limit: 50 })
  } catch { /* non-fatal — company select will just be empty */ }
}

async function extract() {
  extracting.value = true
  error.value = ''
  matchedNotice.value = ''
  try {
    if (target.value === 'Purchase Invoice') {
      mode.value = 'pi'
      await loadCompanies()
      const res = await api.createPurchaseInvoice(props.docName)
      header.value = {
        supplier_name: res.supplier_name,
        matched_supplier: res.matched_supplier,
        suggestion: res.supplier_suggestion || null,
        bill_no: res.extracted?.bill_no,
        bill_date: res.extracted?.bill_date,
        posting_date: res.extracted?.posting_date,
        due_date: res.extracted?.due_date,
        currency: res.currency || res.extracted?.currency || '',
        remarks: res.extracted?.remarks,
        company: res.company || companies.value[0]?.name || ''
      }
      items.value = res.items || []
      piTax.value = { amount: 0, rate: 0, description: '', account: null, ...(res.tax || {}) }
      piSeries.value = res.naming_series || null
      piWarnings.value = res.warnings || []
      updateStock.value = !!res.update_stock
      newLineStockDefault.value = (res.items || []).some(i => !i.stock_locked && i.is_stock_item) ? 1 : 0
      loadWarehouses(header.value.company, res.default_warehouse)
      piValidation.value = res.validation || null
      piDuplicate.value = res.duplicate_of || null
      supplierMatchConfidence.value = res.supplier_match_confidence ?? null
      supplierMultipleMatches.value = !!res.supplier_multiple_matches
      confirmDuplicate.value = false
      if (res.matched_supplier) matchedNotice.value = `Matched existing supplier: ${res.matched_supplier}`
    } else if (entityTypes.includes(target.value)) {
      mode.value = 'entity'
      const res = await api.extractEntity(props.docName, target.value)
      bulkResult.value = null
      if ((res.records || []).length > 1) {
        mode.value = 'entity-bulk'
        bulkFill.value = {}
        bulkRows.value = res.records.map(r => ({
          values: { ...(r.values || {}) },
          matched: r.matched || null,
          match_multiple: !!r.match_multiple,
          // Pre-untick rows that already exist so re-running doesn't make duplicates
          selected: !r.matched,
        }))
        step.value = 2
        return
      }
      fields.value = res.extracted || {}
      entityMatched.value = res.matched || null
      entityMatchConfidence.value = res.match_confidence ?? null
      entityMultipleMatches.value = !!res.match_multiple
    } else {
      mode.value = 'txn'
      await loadCompanies()
      const res = await api.extractTransaction(props.docName, target.value)
      header.value = {
        party_type: res.party_type,
        party_name: res.party_name,
        matched_party: res.matched_party,
        suggestion: res.party_suggestion || null,
        transaction_date: res.extracted?.transaction_date,
        valid_till: res.extracted?.valid_till,
        currency: res.currency || res.extracted?.currency || '',
        remarks: res.extracted?.remarks,
        company: res.company || companies.value[0]?.name || ''
      }
      items.value = res.items || []
      piTax.value = { amount: 0, rate: 0, description: '', account: null, ...(res.tax || {}) }
      piWarnings.value = res.warnings || []
      newLineStockDefault.value = (res.items || []).some(i => !i.stock_locked && i.is_stock_item) ? 1 : 0
      if (res.default_warehouse !== undefined && res.default_warehouse !== null) loadWarehouses(header.value.company, res.default_warehouse)
      else warehouses.value = []
      txnValidation.value = res.validation || null
      txnDuplicate.value = res.duplicate_of || null
      partyMatchConfidence.value = res.party_match_confidence ?? null
      partyMultipleMatches.value = !!res.party_multiple_matches
      confirmDuplicate.value = false
    }
    step.value = 2
  } catch (err) {
    error.value = err.message
  } finally {
    extracting.value = false
  }
}

async function createBulk() {
  creating.value = true
  error.value = ''
  try {
    const picked = bulkRows.value.filter(r => r.selected)
    const res = await api.createEntitiesBulk(target.value, picked.map(r => r.values))
    // Drop the rows that were created so "Back to list" shows only what's left to fix
    const done = new Set(res.created.map(c => picked[c.index]))
    bulkRows.value = bulkRows.value.filter(r => !done.has(r))
    bulkResult.value = res
    step.value = 3
    if (res.created.length) emit('created', { doctype: res.doctype, name: res.created[0].name, bulk: res })
  } catch (err) {
    error.value = err.message
  } finally {
    creating.value = false
  }
}

async function createRecord() {
  creating.value = true
  error.value = ''
  try {
    let res
    if (mode.value === 'pi') {
      res = await api.createPurchaseInvoiceDoc({
        supplier: header.value.matched_supplier || header.value.supplier_name,
        bill_no: header.value.bill_no,
        bill_date: header.value.bill_date,
        posting_date: header.value.posting_date || header.value.bill_date,
        due_date: header.value.due_date,
        company: header.value.company,
        currency: header.value.currency,
        items: items.value,
        remarks: header.value.remarks,
        naming_series: piSeries.value,
        confirm_duplicate: confirmDuplicate.value ? 1 : 0,
        tax_amount: piTax.value.amount || 0,
        tax_rate: piTax.value.rate || 0,
        tax_description: piTax.value.description || '',
        tax_account: piTax.value.account || '',
        update_stock: updateStock.value && hasStockLines.value ? 1 : 0,
        set_warehouse: warehouse.value || ''
      })
    } else if (mode.value === 'entity') {
      res = await api.createEntityDoc(target.value, fields.value)
    } else {
      res = await api.createTransactionDoc(
        target.value,
        {
          party: header.value.matched_party || header.value.party_name,
          party_type: header.value.party_type,
          company: header.value.company,
          currency: header.value.currency,
          transaction_date: header.value.transaction_date,
          valid_till: header.value.valid_till,
          required_by: header.value.valid_till,
          tax_amount: piTax.value.amount || 0,
          tax_rate: piTax.value.rate || 0,
          tax_description: piTax.value.description || '',
          tax_account: piTax.value.account || '',
          warehouse: warehouse.value || ''
        },
        items.value,
        confirmDuplicate.value ? 1 : 0
      )
    }
    created.value = res
    bulkResult.value = null
    step.value = 3
    emit('created', res)
  } catch (err) {
    error.value = err.message
  } finally {
    creating.value = false
  }
}
</script>

<style scoped>
.di-modal-backdrop {
  position: fixed; inset: 0; background: rgba(15,23,42,.5);
  display: flex; align-items: center; justify-content: center; z-index: 50; padding: 16px; overflow-y: auto;
}
.di-modal h2 { margin: 0 0 14px; font-size: 17px; color: var(--di-navy); }
.di-modal-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 20px; }
.di-notice {
  background: #eff6ff; border: 1px solid #bfdbfe; color: #1e40af;
  border-radius: 8px; padding: 8px 12px; font-size: 13px; margin-bottom: 14px;
}
.di-risk-banner {
  border-radius: 8px; padding: 10px 12px; font-size: 13px; margin-bottom: 12px;
}
.di-risk-banner.risk-low {
  background: #f0fdf4; border: 1px solid #bbf7d0; color: #166534;
}
.di-risk-banner.risk-high {
  background: #fef2f2; border: 1px solid #fecaca; color: #991b1b;
}
.di-risk-detail { margin-top: 4px; font-weight: 400; }
.di-checkbox-row { display: flex; align-items: center; gap: 6px; font-size: 13px; cursor: pointer; }
.di-form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.di-hint { font-size: 12px; color: var(--di-muted); margin-top: 10px; }
.di-item-table { width: 100%; border-collapse: collapse; margin-top: 8px; }
.di-item-table th { text-align: left; font-size: 11px; color: var(--di-muted); padding: 4px 6px; }
.di-item-table td { padding: 4px 6px; }
.di-bulk-wrap { max-height: 360px; overflow: auto; border: 1px solid #e2e8f0; border-radius: 8px; }
.di-bulk-wrap thead th { position: sticky; top: 0; background: #fff; z-index: 1; }
.di-row-off td { opacity: .5; }
.di-row-flag { white-space: nowrap; }
.di-flag { font-size: 11px; background: #fef3c7; color: #92400e; border-radius: 4px; padding: 2px 6px; }
.di-bulk-fill { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 12px; }
.di-bulk-fill-ctrl { display: flex; gap: 6px; align-items: flex-start; }
.di-bulk-fill-ctrl > :first-child { flex: 1; }
.di-fail-list { margin: 6px 0 0; padding-left: 18px; font-weight: 400; }
/* Scroll inside the dialog: a centred flex child taller than the backdrop
   has its top cut off with no way to scroll up to it. */
.di-modal-wide { width: 100%; max-width: 760px; max-height: 100%; overflow-y: auto; }
.di-success { display: flex; flex-direction: column; align-items: center; gap: 10px; padding: 24px 0; text-align: center; }
.di-success-icon {
  width: 40px; height: 40px; border-radius: 50%; background: #dcfce7; color: #166534;
  display: flex; align-items: center; justify-content: center; font-size: 20px; font-weight: 700;
}
.di-item-status { font-size: 11px; margin-top: 2px; }
.di-item-status.ok { color: #15803d; }
.di-item-status.new { color: #b45309; }
.di-pi-totals { margin-top: 12px; border-top: 1px solid var(--di-border, #e5e7eb); padding-top: 8px; font-size: 13px; }
.di-pi-totals > div { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 3px 0; }
.di-pi-totals small { display: block; color: var(--di-muted, #64748b); font-size: 11px; }
.di-pi-totals small.warn { color: #b91c1c; }
.di-pi-totals .grand { font-weight: 700; }
.di-tax-input { max-width: 160px; text-align: right; }
.di-created-extra { font-size: 12px; color: var(--di-muted, #64748b); margin-top: 4px; }
.di-stock-cell { text-align: center; }
.di-stock-box { margin-top: 12px; padding: 10px 12px; border: 1px solid var(--di-border, #e5e7eb); border-radius: 8px; font-size: 13px; }
.di-stock-box .di-label { margin-top: 8px; }
</style>
