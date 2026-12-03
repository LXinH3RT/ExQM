<script setup>
import { onMounted, ref } from 'vue'
import { api, ROLE_LABEL } from '../api.js'

const books = ref([])
const details = ref({})
const inbox = ref([])
const err = ref('')
const msg = ref('')
// '' | 文件名（正在从收件箱导入的那个） | '__file__'（正在上传本地文件）
const uploading = ref('')

const ROLES = ['textbook', 'paper', 'misc']
const ROLE_DESC = {
  textbook: '课本 = 『纲』。它的单元知识点是对纲校验与组卷范围的标尺。',
  paper: '有题号的成卷：期中/期末/单元卷、试卷集、自编卷',
  misc: '散题：教辅、讲义、自制资料等，不区分品类',
}

// 纲编辑：直接在单元上改知识点，用于「课本目录没写但实际要考」的考点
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
  } catch (e) { err.value = e.message }
}

async function load() {
  try {
    books.value = await api.get('/api/books')
    inbox.value = await api.get('/api/ingest/inbox')
  } catch (e) { err.value = e.message }
}
async function toggle(b) {
  if (details.value[b.id]) { delete details.value[b.id]; return }
  try { details.value[b.id] = await api.get(`/api/books/${b.id}`) } catch (e) { err.value = e.message }
}
async function importInbox(name) {
  err.value = ''; msg.value = ''
  uploading.value = name
  try {
    const r = await api.post(`/api/ingest/inbox/${encodeURIComponent(name)}/import`)
    msg.value = `已导入：${r.kind === 'catalog' ? '目录' : r.questions_new + ' 新题 / ' + r.questions_updated + ' 更新'}`
    await load()
  } catch (e) { err.value = e.message }
  finally { uploading.value = '' }
}

/**
 * 直接上传一个 bundle JSON 并导入。
 *
 * 为什么要有这个入口：方式一的产物本来只要求「放进 data/inbox/」，
 * 但用户未必知道程序目录在哪、也不一定能方便地往那个目录写文件
 * （包可能被放在只读位置或被沙箱限制）。给一个文件选择框，
 * 方式一就不再依赖「用户会自己找目录」这件不可靠的事。
 *
 * 走 /api/ingest/import-file：服务端读文件、校验、入库，与收件箱那条路
 * 用的是同一个 `bundle_import.import_bundle`，行为完全一致。
 */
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
    // 清空 input，否则选同一个文件不会触发 change
    ev.target.value = ''
  }
}
async function removeInbox(name) {
  try { await api.del(`/api/ingest/inbox/${encodeURIComponent(name)}`); await load() } catch (e) { err.value = e.message }
}

// 导出 bundle：生成一个自包含的 JSON（题图内嵌），拷到另一台电脑导入
async function exportBook(b) {
  err.value = ''; msg.value = ''
  try {
    const r = await api.post(`/api/ingest/export/book/${b.id}`)
    msg.value = `已导出 ${r.questions} 题到 data/inbox/：${r.file}（可直接拷到另一台电脑导入）`
    if (r.warnings?.length) {
      msg.value += `；有 ${r.warnings.length} 条告警：${r.warnings.join('；')}`
    }
    await load()
  } catch (e) { err.value = e.message }
}
onMounted(load)
</script>

<template>
  <h2>资料库</h2>
  <div v-if="err" class="errbox">{{ err }}</div>
  <div v-if="msg" class="warnbox" style="background:#e7f7ec;border-color:#9bdcb0;color:#116632">{{ msg }}</div>

  <div class="card">
    <h3>收件箱 <span class="muted">· data/inbox/ 里待导入的拆解产物</span></h3>

    <!-- 这里**不能**用 v-if="inbox.length" 把整块隐藏。
         收件箱为空时隐藏，用户会以为「一键导入」这个功能不存在——
         而「导入」页明确写着「在资料库页一键导入」，两边对不上。
         空态要把话说清楚：没有文件 + 怎么放进来 + 也可以直接上传。 -->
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

  <div v-for="role in ROLES" :key="role">
    <div v-if="books.some(b => b.role === role)" class="card">
      <h3>{{ ROLE_LABEL[role] }} <span class="muted">· {{ ROLE_DESC[role] }}</span></h3>
      <div v-for="b in books.filter(x => x.role === role)" :key="b.id" style="border-top:1px solid var(--line);padding:10px 0">
        <div class="btnrow" style="justify-content:space-between">
          <b>{{ b.title }}</b>
          <span class="muted">
            {{ b.publisher }} · {{ b.grade }}年级{{ b.semester }} · {{ b.edition_year }}版
            <button style="margin-left:10px" @click="toggle(b)">{{ details[b.id] ? '收起' : '目录' }}</button>
            <button v-if="role !== 'textbook'" style="margin-left:6px" @click="exportBook(b)">导出到文件</button>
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
</template>
