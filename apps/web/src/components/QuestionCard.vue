<script setup>
import { computed, ref } from 'vue'
import { useAsync } from '../composables/useAsync.js'
import { api, DIFF_LABEL, SCOPE_LABEL, STATUS_LABEL, ANSWER_STATUS_LABEL } from '../api.js'
import { renderQuestion, answerToHtml } from '../math.js'
import { confirmAction } from '../composables/useConfirm.js'
import PageViewer from './PageViewer.vue'
import AnswerImagePicker from './AnswerImagePicker.vue'

const props = defineProps({
  q: { type: Object, required: true },
  qtypes: { type: Array, default: () => [] },
  showAnswerTools: { type: Boolean, default: false },
})
const emit = defineEmits(['changed'])

const showAns = ref(false)
const editing = ref(false)
const { err, fail } = useAsync()
const form = ref({})
const answerImages = ref([])
const answerCrops = ref([])
const showPages = ref(false)

const rendered = computed(() => renderQuestion(props.q))
const stemHtml = computed(() => rendered.value.stem)
const optionItems = computed(() => rendered.value.options)
const answerHtml = computed(() => answerToHtml(props.q.answer))
const analysisHtml = computed(() => answerToHtml(props.q.analysis))

function imgSrc(path) {
  if (!path) return ''
  const s = String(path)
  if (s.startsWith('data:') || s.startsWith('http')) return s
  return '/api/images/' + s.replace(/\\/g, '/').replace(/^\/+/, '')
}

const answerChip = computed(() => {
  const st = props.q.answer_status || 'missing'
  return {
    label: ANSWER_STATUS_LABEL[st] || st,
    cls: st === 'present' ? 'ok' : st === 'ai_draft' ? 'warn' : 'bad',
  }
})

function startEdit() {
  form.value = {
    stem: props.q.stem,
    answer: props.q.answer,
    analysis: props.q.analysis || '',
    q_type: props.q.q_type,
    difficulty: props.q.difficulty,
    knowledge_points: (props.q.knowledge_points || []).join('、'),
  }
  answerImages.value = [...(props.q.answer_images || [])]
  answerCrops.value = [...(props.q.answer_crops || [])]
  editing.value = true
}

async function save() {
  err.value = ''
  try {
    const body = {
      ...form.value,
      difficulty: Number(form.value.difficulty),
      knowledge_points: form.value.knowledge_points
        .split(/[、,，]/).map((s) => s.trim()).filter(Boolean),
      answer_images: answerImages.value,
      answer_crops: answerCrops.value,
    }
    await api.patch(`/api/questions/${props.q.id}`, body)
    editing.value = false
    emit('changed')
  } catch (e) { fail(e) }
}

async function removeStemImage(image) {
  if (!confirmAction('删除这张题干图？')) return
  const rest = (props.q.images || []).filter(
    (im) => (im.path || '') !== (image.path || ''))
  await patch({ images: rest })
}

async function patch(body) {
  err.value = ''
  try {
    await api.patch(`/api/questions/${props.q.id}`, body)
    emit('changed')
  } catch (e) { fail(e) }
}

async function registerAlias(item) {
  err.value = ''
  try {
    await api.post(`/api/kp/${item.kp_id}/alias`, { alias: item.alias })
    emit('changed')
  } catch (e) { fail(e) }
}

async function remove() {
  if (!confirmAction('确定删除这道题？')) return
  err.value = ''
  try {
    await api.del(`/api/questions/${props.q.id}`)
    emit('changed')
  } catch (e) { fail(e) }
}
</script>

<template>
  <div class="card">
    <div v-if="!editing">
      <div class="q-stem" v-html="stemHtml"></div>

      <div v-if="optionItems.length" class="q-opts">
        <span v-for="(o, i) in optionItems" :key="i" class="q-opt">
          <b>{{ o.label }}</b><span v-html="o.html"></span>
        </span>
      </div>

      <div class="q-meta">
        <span class="chip brand">{{ q.q_type }}</span>
        <span class="chip">{{ DIFF_LABEL[q.difficulty] || q.difficulty }}</span>
        <span class="chip" :class="{ ok: q.scope_status === 'ok', warn: q.scope_status === 'extension', bad: q.scope_status === 'suspect' }">
          {{ SCOPE_LABEL[q.scope_status] || q.scope_status }}
        </span>
        <span class="chip" :class="{ warn: q.status === 'draft' }">{{ STATUS_LABEL[q.status] || q.status }}</span>
        <span class="chip" :class="answerChip.cls">{{ answerChip.label }}</span>
        <span v-if="q.question_no" class="chip">题号 {{ q.question_no }}</span>
        <span v-for="kp in q.knowledge_points" :key="kp" class="chip">{{ kp }}</span>
        <span v-if="q.unit_name" class="chip">{{ q.unit_name }}</span>
      </div>

      <div v-if="q.source_titles && q.source_titles.length" class="q-meta">
        <span class="muted">
          来源：{{ q.source_titles.join('；') }}
          <template v-if="q.source_titles.length > 1">（共 {{ q.source_titles.length }} 份）</template>
        </span>
      </div>

      <div v-if="q.images && q.images.length" class="qimgs">
        <a v-for="(im, i) in q.images" :key="im.path || i"
           class="qimg" :href="imgSrc(im.path)" target="_blank" rel="noopener">
          <img :src="imgSrc(im.path)" :alt="`题图 ${i + 1}`" loading="lazy" />
        </a>
      </div>

      <div v-if="q.scope_reason" class="warnbox" style="margin:8px 0 0">
        对纲说明：{{ q.scope_reason }}
      </div>
      <div v-if="q.scope_alias_suggestions && q.scope_alias_suggestions.length" class="btnrow" style="margin-top:8px">
        <span class="muted">近似命中：</span>
        <button v-for="item in q.scope_alias_suggestions" :key="item.alias"
                @click="registerAlias(item)">
          把「{{ item.alias }}」登记为「{{ item.canonical }}」的别名
        </button>
      </div>
      <div v-if="err" class="errbox" style="margin-top:8px">{{ err }}</div>

      <details style="margin-top:8px" :open="showAns" @toggle="showAns = $event.target.open">
        <summary>答案{{ q.analysis ? ' / 解析' : '' }}</summary>
        <div class="q-answer">
          <span class="cap">答案</span>
          <span v-if="q.answer" v-html="answerHtml"></span>
          <span v-else class="muted">（未填写）</span>
        </div>
        <div v-if="(q.answer_images && q.answer_images.length)" class="qimg">
          <img
            v-for="(u, i) in q.answer_images"
            :key="i"
            :src="imgSrc(u)"
            alt="答案图"
          />
        </div>
        <div v-if="q.analysis" class="q-answer">
          <span class="cap">解析</span><span v-html="analysisHtml"></span>
        </div>
      </details>

      <div class="btnrow" style="margin-top:10px">
        <button @click="startEdit">编辑</button>
        <button v-if="q.book_id" @click="showPages = true">对照原卷</button>
        <template v-if="showAnswerTools">
          <button v-if="q.answer_status !== 'present'" @click="startEdit">
            补答案图
          </button>
          <button v-if="q.answer_status === 'ai_draft'" @click="patch({ answer_status: 'present' })">
            确认 AI 答案
          </button>
        </template>
        <button v-if="q.status !== 'confirmed'" @click="patch({ status: 'confirmed' })">确认入池</button>
        <button v-if="q.scope_status === 'suspect'" @click="patch({ scope_status: 'extension', scope_reason: q.scope_reason || '确认保留为提优题' })">
          标为提优
        </button>
        <button v-if="q.status !== 'rejected'" class="danger" @click="patch({ status: 'rejected' })">驳回</button>
        <button class="danger" @click="remove">删除</button>
      </div>
    </div>

    <div v-else>
      <label class="f"><span>题干（公式用 $...$ 定界）</span><textarea v-model="form.stem"></textarea></label>
      <label class="f"><span>答案</span><textarea v-model="form.answer"></textarea></label>
      <label class="f"><span>解析（可空）</span><textarea v-model="form.analysis"></textarea></label>
      <div class="grid cols2">
        <label class="f"><span>题型</span>
          <select v-model="form.q_type">
            <option v-for="t in qtypes" :key="t" :value="t">{{ t }}</option>
          </select>
        </label>
        <label class="f"><span>难度</span>
          <select v-model="form.difficulty">
            <option v-for="d in [1,2,3,4,5]" :key="d" :value="d">{{ d }} · {{ DIFF_LABEL[d] }}</option>
          </select>
        </label>
      </div>
      <label class="f"><span>知识点（顿号分隔）</span><input v-model="form.knowledge_points" /></label>
      <div v-if="(q.images && q.images.length)" class="f">
        <span>题干内嵌图</span>
        <div class="thumbs">
          <div v-for="(im, i) in q.images" :key="i" class="thumb">
            <img :src="imgSrc(im.path)" alt="题干图" />
            <button type="button" class="del" @click="removeStemImage(im)">×</button>
          </div>
        </div>
      </div>
      <div class="f"><span>或上传答案图</span>
        <AnswerImagePicker
          :question-id="q.id"
          v-model="answerImages"
          v-model:crops="answerCrops"
        />
      </div>
      <div v-if="err" class="errbox">{{ err }}</div>
      <div class="btnrow">
        <button class="primary" @click="save">保存</button>
        <button @click="editing = false">取消</button>
      </div>
    </div>
  </div>

  <PageViewer v-model:open="showPages" :book-id="q.book_id"
              :book-title="q.book_title" :page-hint="q.source_page" />
</template>

<style scoped>
.thumbs { display: flex; flex-wrap: wrap; gap: 8px; }
.thumb { position: relative; width: 84px; height: 84px; border: 1px solid #ddd; }
.thumb img { width: 100%; height: 100%; object-fit: cover; }
.thumb .del {
  position: absolute; top: -6px; right: -6px; width: 20px; height: 20px;
  border-radius: 50%; border: none; background: #c0392b; color: #fff;
  cursor: pointer; line-height: 1;
}
.q-stem {
  line-height: 1.9;
  word-break: break-word;
}
.q-stem :deep(.katex),
.q-answer :deep(.katex) {
  font-size: 1.02em;
}
.q-stem :deep(.katex-display) {
  margin: 0.4em 0;
}
.qimgs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin: 8px 0;
}
.qimg img {
  max-width: 360px;
  max-height: 280px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  margin: 6px 0;
  background: #fff;
}
.qimgs .qimg { display: block; line-height: 0; }
.qimgs .qimg img { margin: 0; cursor: zoom-in; }
.q-opts {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 22px;
  margin: 8px 0 4px;
}
.q-opt {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  line-height: 1.8;
}
.q-stem :deep(.qimg-inline) {
  display: inline-block;
  vertical-align: middle;
  margin: 4px 6px;
}
.q-stem :deep(.qimg-inline img) {
  max-width: 200px;
  max-height: 150px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}
.btn-like {
  display: inline-flex;
  align-items: center;
  padding: 6px 12px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  cursor: pointer;
  background: #fff;
  font-size: 13px;
}
.btn-like:hover { background: #f8fafc; }
</style>
