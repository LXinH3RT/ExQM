<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useAsync } from '../composables/useAsync.js'
import { api, ROLE_LABEL } from '../api.js'
import { confirmAction } from '../composables/useConfirm.js'

const books = ref([])
const details = ref({})
const inbox = ref([])
const { err, fail } = useAsync()
const msg = ref('')
const uploading = ref('')

const ROLES = ['textbook', 'paper', 'misc']
const ROLE_DESC = {
  textbook: '课本 = 『纲』。它的单元知识点是对纲校验与组卷范围的标尺。',
  paper: '有题号的成卷：期中/期末/单元卷、试卷集、自编卷',
  misc: '散题：教辅、讲义、自制资料等，不区分品类',
}

const editingUnit = ref(null)
const kpDraft = ref('')

function startKpEdit(u) {
  editingUnit.value = u.id
  kpDraft.value = (u.knowledge_points || []).join('\n')
}
async function saveKp(bookId, u) {
  err.value = ''; msg.value = ''
  try {
    const r = await api.patch(`/api/books/units/${u.id}`, {
      knowledge_points: kpDraft.value.split('\n').map(s => s.trim()).filter(Boolean),
    })
    editingUnit.value = null
    details.value[bookId] = await api.get(`/api/books/${bookId}`)
    msg.value = `已更新「${u.name}」纲，共 ${r.knowledge_points.length} 个知识点`
    if (r.stale_questions?.length) {
      msg.value += `；有 ${r.stale_questions.length} 道疑似超纲题现在可以重新对纲了（题目页重新确认即可）`
    }
  } catch (e) { fail(e) }
}

async function load() {
  try {
    const qs = new URLSearchParams()
    if (f.q) qs.set('q', f.q.trim())
    if (f.role) qs.set('role', f.role)
    if (f.grade !== '') qs.set('grade', f.grade)
    if (f.semester) qs.set('semester', f.semester)
    if (f.publisher) qs.set('publisher', f.publisher)
    if (f.exam_year !== '') qs.set('exam_year', f.exam_year)
    if (f.edition_year !== '') qs.set('edition_year', f.edition_year)
    const suffix = qs.toString() ? `?${qs}` : ''
    books.value = await api.get(`/api/books${suffix}`)
    inbox.value = await api.get('/api/ingest/inbox')
  } catch (e) { fail(e) }
}

const f = reactive({
  q: '', role: '', grade: '', semester: '', publisher: '',
  exam_year: '', edition_year: '',
})
const facets = ref({ grade: [], semester: [], subject: [], publisher: [],
                     exam_year: [], edition_year: [], exam_year_unlabeled: 0 })

async function loadFacets() {
  try { facets.value = await api.get('/api/books/facets') } catch (e) { fail(e) }
}

function resetFilters() {
  f.q = ''; f.role = ''; f.grade = ''; f.semester = ''
  f.publisher = ''; f.exam_year = ''; f.edition_year = ''
  load()
}

const hasFilter = computed(() =>
  Boolean(f.q || f.role || f.grade !== '' || f.semester
          || f.publisher || f.exam_year !== '' || f.edition_year !== ''))
async function toggle(b) {
  if (details.value[b.id]) { delete details.value[b.id]; return }
  try { details.value[b.id] = await api.get(`/api/books/${b.id}`) } catch (e) { fail(e) }
}

const pendingDelete = ref(null)

async function askDelete(b) {
  err.value = ''; msg.value = ''
  let n = 0
  let units = 0
  try {
    const d = await api.get(`/api/books/${b.id}`)
    units = (d.units || []).length
    n = (d.units || []).reduce((s, u) => s + (u.question_count || 0), 0)
  } catch (e) { fail(e); return }
  pendingDelete.value = { book: b, questions: n, units }
}

function cancelDelete() { pendingDelete.value = null }

async function confirmDelete() {
  const pd = pendingDelete.value
  if (!pd) return
  err.value = ''; msg.value = ''
  try {
    const r = await api.del(`/api/books/${pd.book.id}`)
    const parts = [`已删除「${pd.book.title}」`]
    if (r.removed_questions) parts.push(`连同 ${r.removed_questions} 道题`)
    if (r.removed_image_files) parts.push(`${r.removed_image_files} 张题图`)
    msg.value = parts.join('，')
    pendingDelete.value = null
    delete details.value[pd.book.id]
    await load()
  } catch (e) { fail(e) }
}

async function replaceBook(b, ev) {
  const file = ev.target.files?.[0]
  ev.target.value = ''
  if (!file) return
  err.value = ''; msg.value = ''
  if (!confirmAction(`替换「${b.title}」会先删除它现有的题目，再导入所选文件。\n此操作不可撤销，继续？`)) return
  try {
    const r = await api.del(`/api/books/${b.id}`)
    msg.value = `已删除旧数据（${r.removed_questions || 0} 道题），正在导入新文件…`
    const fd = new FormData()
    fd.append('file', file)
    const imported = await api.postForm('/api/ingest/import-file', fd)
    const detail = imported.kind === 'catalog'
      ? `纲 ${imported.units || 0} 个单元`
      : `新题 ${imported.questions_new || 0} 道 / 更新 ${imported.questions_updated || 0} 道`
    msg.value = `已替换「${b.title}」：删除 ${r.removed_questions || 0} 道旧题，${detail}`
    await load()
  } catch (e) { fail(e) }
}
async function importInbox(name) {
  err.value = ''; msg.value = ''
  uploading.value = name
  try {
    const r = await api.post(`/api/ingest/inbox/${encodeURIComponent(name)}/import`)
    msg.value = `已导入：${r.kind === 'catalog' ? '目录' : r.questions_new + ' 新题 / ' + r.questions_updated + ' 更新'}`
    await load()
  } catch (e) { fail(e) }
  finally { uploading.value = '' }
}

async function onBundleFile(ev) {
  const file = ev.target.files?.[0]
  if (!file) return
  err.value = ''; msg.value = ''
  uploading.value = '__file__'
  try {
    const fd = new FormData()
    fd.append('file', file)
    const r = await api.postForm('/api/ingest/import-file', fd)
    msg.value = r.kind === 'catalog'
      ? `已导入纲：${r.units} 个单元（${r.book_id ? '书 id ' + r.book_id : ''}）`
      : `已导入题目：${r.questions_new} 新 / ${r.questions_updated} 更新`
    if (r.warnings?.length) {
      msg.value += `；${r.warnings.length} 条提示：${r.warnings.slice(0, 3).join('；')}`
    }
    await load()
  } catch (e) {
    err.value = `导入失败：${e.message}`
  } finally {
    uploading.value = ''
    ev.target.value = ''
  }
}
async function removeInbox(name) {
  try { await api.del(`/api/ingest/inbox/${encodeURIComponent(name)}`); await load() } catch (e) { fail(e) }
}

async function exportBook(b) {
  err.value = ''; msg.value = ''
  try {
    const r = await api.post(`/api/ingest/export/book/${b.id}`)
    msg.value = `已导出 ${r.questions} 题到 data/inbox/：${r.file}（可直接拷到另一台电脑导入）`
    if (r.warnings?.length) {
      msg.value += `；有 ${r.warnings.length} 条告警：${r.warnings.join('；')}`
    }
    await load()
  } catch (e) { fail(e) }
}
onMounted(async () => { await loadFacets(); await load() })
</script>

<template>
  <h2>资料库</h2>
  <div v-if="err" class="errbox">{{ err }}</div>
  <div v-if="msg" class="warnbox" style="background:#e7f7ec;border-color:#9bdcb0;color:#116632">{{ msg }}</div>

  <div class="card">
    <h3>收件箱 <span class="muted">· data/inbox/ 里待导入的拆解产物</span></h3>

    <table v-if="inbox.length" class="table">
      <tr><th>文件</th><th>大小</th><th>操作</th></tr>
      <tr v-for="f in inbox" :key="f.file">
        <td>{{ f.file }}</td><td>{{ (f.size / 1024).toFixed(1) }} KB</td>
        <td class="btnrow">
          <button class="primary" :disabled="uploading === f.file" @click="importInbox(f.file)">
            {{ uploading === f.file ? '导入中…' : '校验并导入' }}
          </button>
          <button class="danger" @click="removeInbox(f.file)">丢弃</button>
        </td>
      </tr>
    </table>

    <p v-else class="muted" style="margin:6px 0">
      收件箱现在是空的。把本地 Agent 拆出的 <code>.json</code> 放进程序目录的
      <code>data/inbox/</code> 后刷新本页就会出现在这里；
      也可以直接用下面这个入口上传，不必自己找目录。
    </p>

    <div style="margin-top:12px;border-top:1px solid var(--line);padding-top:12px">
      <label class="f">
        <span>直接上传 bundle 文件（方式一的产物，<code>.json</code>）</span>
        <input type="file" accept="application/json,.json" @change="onBundleFile"
               :disabled="uploading === '__file__'" />
      </label>
      <div v-if="uploading === '__file__'" class="muted">正在导入…</div>
      <div class="muted">
        导完会立刻出现在上面的书目里。课本纲（catalog）与题目（question）
        两种 bundle 都能传；一次一个文件。
      </div>
    </div>
  </div>

  <div class="card">
    <h3>筛选与搜索</h3>
    <div class="grid cols3">
      <label class="f"><span>搜索（标题 / 出版社 / 文件名）</span>
        <input v-model="f.q" placeholder="如：厦门一中、期中、人教版"
               @keyup.enter="load" />
      </label>
      <label class="f"><span>类型</span>
        <select v-model="f.role" @change="load">
          <option value="">全部</option>
          <option v-for="r in ROLES" :key="r" :value="r">{{ ROLE_LABEL[r] }}</option>
        </select>
      </label>
      <label class="f"><span>年级</span>
        <select v-model="f.grade" @change="load">
          <option value="">全部</option>
          <option v-for="g in facets.grade" :key="g.value" :value="g.value">
            {{ g.label }}（{{ g.count }}）
          </option>
        </select>
      </label>
      <label class="f"><span>学期</span>
        <select v-model="f.semester" @change="load">
          <option value="">全部</option>
          <option v-for="s in facets.semester" :key="s.value" :value="s.value">
            {{ s.label }}（{{ s.count }}）
          </option>
        </select>
      </label>
      <label class="f"><span>考学年份</span>
        <select v-model="f.exam_year" @change="load">
          <option value="">全部</option>
          <option v-for="y in facets.exam_year" :key="y.value" :value="y.value">
            {{ y.label }}（{{ y.count }}）
          </option>
          <option v-if="facets.exam_year_unlabeled" value="__none__">
            未标注（{{ facets.exam_year_unlabeled }}）
          </option>
        </select>
      </label>
      <label class="f"><span>教材版别年份</span>
        <select v-model="f.edition_year" @change="load">
          <option value="">全部</option>
          <option v-for="y in facets.edition_year" :key="y.value" :value="y.value">
            {{ y.label }}（{{ y.count }}）
          </option>
        </select>
      </label>
    </div>
    <div class="btnrow" style="margin-top:8px">
      <button class="primary" @click="load">查询</button>
      <button v-if="hasFilter" @click="resetFilters">重置</button>
      <span class="muted">
        共 {{ books.length }} 本<template v-if="hasFilter">（已筛选）</template>
      </span>
    </div>
  </div>

  <div v-if="!books.length" class="card">
    <p v-if="hasFilter" class="muted" style="margin:6px 0">
      没有符合条件的书册。可以放宽条件，或点上面的「重置」看全部。
    </p>
    <p v-else class="muted" style="margin:6px 0">
      还没有任何书册。用上面的收件箱或「上传拆解产物」导入第一份。
    </p>
  </div>

  <div v-for="role in ROLES" :key="role">
    <div v-if="books.some(b => b.role === role)" class="card">
      <h3>{{ ROLE_LABEL[role] }} <span class="muted">· {{ ROLE_DESC[role] }}</span></h3>
      <div v-for="b in books.filter(x => x.role === role)" :key="b.id" style="border-top:1px solid var(--line);padding:10px 0">
        <div class="btnrow" style="justify-content:space-between">
          <b>{{ b.title }}</b>
          <span class="muted">
            {{ b.publisher }} · {{ b.grade }}年级{{ b.semester }} · {{ b.edition_year }}版
            <template v-if="b.exam_year"> · <span class="chip">{{ b.exam_year }} 学年</span></template>
            <button style="margin-left:10px" @click="toggle(b)">{{ details[b.id] ? '收起' : '目录' }}</button>
            <button v-if="role !== 'textbook'" style="margin-left:6px" @click="exportBook(b)">导出到文件</button>
            <label v-if="role !== 'textbook'" class="replacebtn">
              替换
              <input type="file" accept=".json,.zip" style="display:none"
                     @change="replaceBook(b, $event)" />
            </label>
            <button class="danger" style="margin-left:6px" @click="askDelete(b)">删除</button>
          </span>
        </div>
        <div v-if="details[b.id]" style="margin-top:10px">
          <div v-for="u in details[b.id].units" :key="u.id" style="margin-bottom:10px">
            <b>{{ u.seq }}. {{ u.name }}</b>
            <span class="chip" style="margin-left:8px">{{ u.question_count }} 题</span>
            <button v-if="b.role === 'textbook'" style="margin-left:8px"
                    @click="editingUnit === u.id ? editingUnit = null : startKpEdit(u)">
              {{ editingUnit === u.id ? '取消' : '编辑纲' }}
            </button>
            <div v-if="editingUnit !== u.id"><span v-for="kp in u.knowledge_points" :key="kp" class="chip">{{ kp }}</span></div>
            <div v-else style="margin-top:8px">
              <label class="f">
                <span>知识点（一行一个，顺序即显示顺序）</span>
                <textarea v-model="kpDraft" rows="10"></textarea>
              </label>
              <div class="btnrow">
                <button class="primary" @click="saveKp(b.id, u)">保存到本章纲</button>
                <button @click="editingUnit = null">取消</button>
              </div>
              <div class="muted">
                只影响本章。改完后，原本因「纲缺此考点」被判为疑似超纲的题目需要到「待审核」页重新确认。
              </div>
            </div>
            <div v-if="u.lessons.length" class="muted">课时：{{ u.lessons.map(l => l.name + (l.pages ? `(${l.pages})` : '')).join(' / ') }}</div>
          </div>
        </div>
      </div>
    </div>
  </div>

  <div v-if="pendingDelete" class="modal-mask" @click.self="cancelDelete">
    <div class="modal">
      <h3>删除「{{ pendingDelete.book.title }}」</h3>
      <p v-if="pendingDelete.questions || pendingDelete.units">
        这本书下
        <b v-if="pendingDelete.units">{{ pendingDelete.units }} 个单元</b>
        <b v-if="pendingDelete.questions">、{{ pendingDelete.questions }} 道题</b>
        会一并删除，题图也会在不再被其他题目引用时删除。
      </p>
      <p v-else>这本书没有关联题目，删除后只移除书册条目。</p>
      <p class="warnbox" style="margin-top:10px">
        删除后无法恢复。若要换一份新文件，建议改用列表里的「替换」，
        它会先删旧数据再导入。
      </p>
      <div class="btnrow" style="margin-top:12px">
        <button class="danger" @click="confirmDelete">确认删除</button>
        <button @click="cancelDelete">取消</button>
      </div>
    </div>
  </div>
</template>
