<script setup>
import { onMounted, watch } from 'vue'
import { ANSWER_STATUS_LABEL } from '../../api.js'
import { useBatchAnswers } from '../../composables/useBatchAnswers.js'
import { stripMath } from '../../math.js'

const emit = defineEmits(['changed', 'staged'])

const {
  err, msg, parsing, batches, selectedBatch, batchDetail, rawText,
  parseResult, staged, answerDrafts, onlyMissing,
  batchLabel, batchMissing, shownItems, itemView, batchProgress,
  load, parseOnly, applyAll, rematch, editAnswer, saveAnswer,
  uploadAnswerImage,
} = useBatchAnswers()

watch(() => staged.value.length, (n) => emit('staged', n), { immediate: true })

onMounted(load)
</script>

<template>
  <div v-if="err" class="errbox">{{ err }}</div>
  <div v-if="msg" class="warnbox" style="background:#e7f7ec;border-color:#9bdcb0;color:#116632">{{ msg }}</div>

  <div class="card">
    <h3>① 选一份卷子</h3>
    <div class="grid cols2">
      <label class="f"><span>导入批次</span>
        <select v-model="selectedBatch">
          <option value="">—</option>
          <option v-for="b in batches" :key="b.id" :value="b.id">
            {{ b.book_title }}{{ batchLabel(b) }}（{{ b.question_count }} 题）
          </option>
        </select>
      </label>
      <div class="f" v-if="batchDetail">
        <span>本批进度</span>
        <div class="muted">
          共 {{ batchDetail.items.length }} 题 · 待补 {{ batchMissing.length }} 题
          <template v-if="batchDetail.batch.doc_date"> · 期次 {{ batchDetail.batch.doc_date }}</template>
        </div>
        <div class="bar"><i :style="{ width: batchProgress + '%' }"></i></div>
        <div class="muted" style="font-size:12px">已完成 {{ batchProgress }}%</div>
      </div>
    </div>
    <p v-if="!batches.length" class="muted">还没有导入任何文档。先在「导入」或「资料库」里入库一份卷子。</p>
  </div>

  <div class="card" v-if="batchDetail">
    <h3>② 整份卷子：粘贴答案清单</h3>
    <p class="muted" style="margin-top:0">
      支持「1.B 2.C 3.D」、「1．A」换行写法、区间「1-5 BACDA」、「3. 解：…」解答文本。
      只有题号能精确匹配的会自动落库；其余进入下方暂存区，不会丢弃。
    </p>
    <textarea v-model="rawText" rows="7" style="width:100%"
              placeholder="1.B&#10;2.C&#10;3. 解：原式=2ab，代入得 -2"></textarea>
    <div class="btnrow">
      <button @click="parseOnly" :disabled="parsing || !rawText.trim()">先预览匹配</button>
      <button class="primary" @click="applyAll" :disabled="parsing || !rawText.trim()">
        应用（仅精确匹配）
      </button>
    </div>

    <div v-if="parseResult && parseResult.items" style="margin-top:10px">
      <div v-for="it in parseResult.items" :key="it.question_no + it.raw"
           style="padding:4px 0;border-bottom:1px solid #f1f5f9">
        <span class="chip" :class="it.matched ? 'ok' : 'bad'">
          {{ it.matched ? '自动匹配' : '需确认' }}
        </span>
        <b>{{ it.question_no || '（无题号）' }}</b>
        <span class="muted">→ {{ it.answer }}</span>
        <div v-if="it.candidates && it.candidates.length" class="muted" style="font-size:12px">
          候选：{{ stripMath(it.candidates[0].stem) }}（{{ it.candidates[0].level }}，{{ it.candidates[0].confidence }}）
        </div>
      </div>
    </div>
  </div>

  <div class="card" v-if="staged.length">
    <h3>③ 待匹配暂存区（{{ staged.length }}）</h3>
    <p class="muted" style="margin-top:0">
      这些答案在所选卷子里找不到对应题号，通常是题号识别有偏差。可重新匹配，
      或直接丢弃后改用下面的逐题补全。
    </p>
    <div class="btnrow"><button @click="rematch">重新匹配</button></div>
    <div v-for="s in staged" :key="s.id" style="padding:4px 0;border-bottom:1px solid #f1f5f9">
      <b>{{ s.question_no || '（无题号）' }}</b>
      <span class="muted">：{{ s.answer }}</span>
      <span class="warnbox" style="display:inline-block;margin-left:8px;padding:0 6px">{{ s.reason }}</span>
    </div>
  </div>

  <div class="card" v-if="batchDetail">
    <h3>④ 单题补答案</h3>
    <label class="f" style="display:flex;align-items:center;gap:8px;max-width:260px">
      <input type="checkbox" v-model="onlyMissing" style="width:auto" />
      <span style="color:var(--ink)">只看待补的题（{{ batchMissing.length }}）</span>
    </label>
    <p v-if="!shownItems.length" class="muted">这份卷子的答案已经齐了。</p>

    <div v-for="it in shownItems" :key="it.source_id"
         style="padding:8px 0;border-bottom:1px solid var(--line)">
      <div class="q-meta">
        <b>{{ it.question_no ? '第 ' + it.question_no + ' 题' : '（无题号）' }}</b>
        <span class="chip">{{ it.q_type || '—' }}</span>
        <span class="chip" :class="it.answer_status === 'present' ? 'ok' : 'bad'">
          {{ ANSWER_STATUS_LABEL[it.answer_status] || it.answer_status }}
        </span>
        <span v-if="it.difficulty" class="chip">难度 {{ it.difficulty }}</span>
      </div>
      <div class="stemprev" v-html="itemView[it.source_id].stem"></div>
      <div v-if="itemView[it.source_id].options.length" class="q-opts">
        <span v-for="(o, i) in itemView[it.source_id].options" :key="i" class="q-opt">
          <b>{{ o.label }}</b><span v-html="o.html"></span>
        </span>
      </div>

      <div v-if="it.answer" class="q-answer" style="margin:4px 0">
        <span class="cap">当前答案</span>{{ stripMath(it.answer).slice(0, 120) }}
      </div>

      <div v-if="!answerDrafts[it.source_id]" class="btnrow">
        <button @click="editAnswer(it)">{{ it.answer ? '修改答案' : '补答案' }}</button>
        <label class="btn-like">
          上传答案图
          <input type="file" accept="image/*" style="display:none"
                 @change="uploadAnswerImage(it, $event)" />
        </label>
        <a v-if="it.question_id" :href="`#/questions`" class="muted">在题库中查看完整题面</a>
      </div>

      <div v-else style="margin-top:6px">
        <label class="f"><span>答案（公式用 $...$ 定界）</span>
          <textarea v-model="answerDrafts[it.source_id].answer" rows="3"></textarea>
        </label>
        <label class="f" style="max-width:280px"><span>答案来源</span>
          <select v-model="answerDrafts[it.source_id].answer_status">
            <option value="present">人工确认（有答案）</option>
            <option value="ai_draft">AI 生成（卷面标注待核）</option>
          </select>
        </label>
        <div class="btnrow">
          <button class="primary" @click="saveAnswer(it)">保存答案</button>
          <button @click="delete answerDrafts[it.source_id]">取消</button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.stemprev {
  margin: 4px 0;
  line-height: 1.85;
}
.stemprev :deep(.qimg-inline) {
  display: inline-block;
  vertical-align: middle;
  margin: 4px 6px;
}
.stemprev :deep(.qimg-inline img) {
  max-width: 180px;
  max-height: 130px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}
.q-opts {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 20px;
  margin: 4px 0 6px;
}
.q-opt {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.q-opt :deep(.qimg-inline img) {
  max-width: 150px;
  max-height: 110px;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}
.bar {
  height: 6px;
  background: #e8eef6;
  border-radius: 3px;
  overflow: hidden;
  margin: 4px 0 2px;
}
.bar > i {
  display: block;
  height: 100%;
  background: #4a90d9;
  transition: width 0.25s;
}
</style>
