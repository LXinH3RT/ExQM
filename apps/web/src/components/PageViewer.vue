<template>
  <div v-if="open" class="mask" @click.self="close">
    <div class="panel">
      <div class="head">
        <span class="ttl">{{ title }}</span>
        <span class="muted" v-if="pages.length">
          共 {{ pages.length }} 页<template v-if="hint"> · {{ hint }}</template>
        </span>
        <button class="x" @click="close">关闭</button>
      </div>

      <div v-if="loading" class="muted pad">正在读取原卷……</div>
      <div v-else-if="!pages.length" class="muted pad">
        这本书还没有原卷图。拆解时附上 PDF 才会生成——<br />
        没有原卷图不影响审核，只是不能对照原卷。
      </div>

      <template v-else>
        <div class="bar">
          <button :disabled="idx <= 0" @click="idx -= 1">上一页</button>
          <span class="pos">第 {{ idx + 1 }} / {{ pages.length }} 页</span>
          <button :disabled="idx >= pages.length - 1" @click="idx += 1">下一页</button>
          <select v-model.number="idx" class="jump">
            <option v-for="(p, i) in pages" :key="p.id" :value="i">
              第 {{ p.page_no ?? i + 1 }} 页
            </option>
          </select>
          <a v-if="cur" :href="src(cur.path)" target="_blank" rel="noopener">原图</a>
        </div>
        <div class="viewer" @click="zoom = !zoom">
          <img v-if="cur" :src="src(cur.path)" :class="{ zoom }"
               :alt="`第 ${cur.page_no} 页`" />
        </div>
        <div class="muted tip">点击图片可放大／还原</div>
      </template>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { api } from '../api.js'

const props = defineProps({
  open: { type: Boolean, default: false },
  bookId: { type: [Number, String], default: null },
  bookTitle: { type: String, default: '' },
  pageHint: { type: String, default: '' },
})
const emit = defineEmits(['update:open'])

const pages = ref([])
const idx = ref(0)
const zoom = ref(false)
const loading = ref(false)
const title = computed(() => props.bookTitle
  ? `原卷 · ${props.bookTitle}` : '原卷')
const hint = computed(() => props.pageHint
  ? `题目在原卷第 ${props.pageHint} 页附近` : '')
const cur = computed(() => pages.value[idx.value] || null)

function src(path) {
  if (!path) return ''
  const s = String(path)
  if (s.startsWith('data:') || s.startsWith('http')) return s
  return '/api/images/' + s.replace(/\\/g, '/').replace(/^\/+/, '')
}

function close() {
  emit('update:open', false)
  zoom.value = false
}

async function load() {
  if (!props.bookId) {
    pages.value = []
    return
  }
  loading.value = true
  try {
    const r = await api.get(`/api/books/${props.bookId}/pages`)
    pages.value = r.pages || []
    idx.value = guessIndex()
  } catch {
    pages.value = []
  } finally {
    loading.value = false
  }
}

function guessIndex() {
  const hint = String(props.pageHint || '').trim()
  if (!hint) return 0
  const first = Number((hint.match(/\d+/) || [])[0])
  if (!first) return 0
  const i = pages.value.findIndex(p => Number(p.page_no) === first)
  return i >= 0 ? i : 0
}

watch(() => props.open, v => { if (v) load() })
watch(() => props.bookId, () => { if (props.open) load() })
</script>

<style scoped>
.mask {
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.55);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 60;
}
.panel {
  background: #fff;
  border-radius: 10px;
  width: min(1100px, 94vw);
  max-height: 92vh;
  display: flex;
  flex-direction: column;
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.3);
}
.head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 16px;
  border-bottom: 1px solid #e2e8f0;
}
.ttl { font-weight: 600; }
.head .muted { font-size: 13px; }
.x { margin-left: auto; }
.pad { padding: 20px 16px; }
.bar {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 16px;
  border-bottom: 1px solid #eef2f7;
  flex-wrap: wrap;
}
.pos { font-size: 13px; color: #475569; }
.jump { max-width: 140px; }
.viewer {
  overflow: auto;
  padding: 12px;
  flex: 1;
  background: #f1f5f9;
  text-align: center;
  cursor: zoom-in;
}
.viewer img {
  max-width: 100%;
  max-height: 66vh;
  border: 1px solid #cbd5e1;
  background: #fff;
}
.viewer img.zoom {
  max-width: none;
  max-height: none;
  cursor: zoom-out;
}
.tip { padding: 6px 16px 12px; font-size: 12px; }
</style>
