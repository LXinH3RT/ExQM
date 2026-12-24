<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useAsync } from '../composables/useAsync.js'
import { api } from '../api'

const props = defineProps({
  questionId: { type: Number, required: true },
  modelValue: { type: Array, default: () => [] },
  crops: { type: Array, default: () => [] },
})
const emit = defineEmits(['update:modelValue', 'update:crops'])

const open = ref(false)
const loading = ref(false)
const { err, fail } = useAsync()
const pages = ref([])
const activeSource = ref(0)
const picked = ref([])
const cropping = ref(null)
const cropRect = ref(null)
const busy = ref(false)

const selectedSource = computed(() =>
  pages.value[activeSource.value] || { pages: [] })

async function toggle() {
  open.value = !open.value
  if (open.value && !pages.value.length) await load()
}

async function load() {
  loading.value = true
  err.value = ''
  try {
    const r = await api.get(`/api/questions/${props.questionId}/answer-source-pages`)
    pages.value = r.sources || []
    activeSource.value = 0
  } catch (e) {
    fail(e)
  } finally {
    loading.value = false
  }
}

function togglePick(url) {
  const i = picked.value.indexOf(url)
  if (i >= 0) picked.value.splice(i, 1)
  else picked.value.push(url)
}

function addPicked() {
  if (!picked.value.length) return
  const merged = [...props.modelValue, ...picked.value.filter(
    (u) => !props.modelValue.includes(u))]
  emit('update:modelValue', merged)
  picked.value = []
}

function removeAt(index) {
  const next = [...props.modelValue]
  next.splice(index, 1)
  emit('update:modelValue', next)
  if (props.crops.length) {
    const crops = [...props.crops]
    crops.splice(index, 1)
    emit('update:crops', crops)
  }
}

async function startCrop(url, existing) {
  cropping.value = { url, ready: false, index: existing == null ? -1 : existing }
  cropRect.value = null
  await new Promise((r) => setTimeout(r, 30))
  if (existing == null) return
  const crop = props.crops[existing]
  if (!crop || crop.url !== url) return
  const img = document.getElementById('crop-stage')?.querySelector('img')
  if (!img) return
  const stage = img.parentElement.getBoundingClientRect()
  const scaleX = stage.width / img.naturalWidth
  const scaleY = stage.height / img.naturalHeight
  cropRect.value = {
    x: crop.x * scaleX,
    y: crop.y * scaleY,
    w: crop.w * scaleX,
    h: crop.h * scaleY,
    rect: stage,
  }
}

function onCropImgLoad() {
  if (cropping.value) cropping.value.ready = true
}

function beginDrag(ev) {
  const stage = document.getElementById('crop-stage')
  if (!stage) return
  const rect = stage.getBoundingClientRect()
  const startX = ev.clientX - rect.left
  const startY = ev.clientY - rect.top
  cropRect.value = { x: startX, y: startY, w: 0, h: 0, rect }

  function move(e) {
    const x = e.clientX - rect.left
    const y = e.clientY - rect.top
    cropRect.value = {
      x: Math.min(startX, x),
      y: Math.min(startY, y),
      w: Math.abs(x - startX),
      h: Math.abs(y - startY),
      rect,
    }
  }

  function up() {
    window.removeEventListener('mousemove', move)
    window.removeEventListener('mouseup', up)
  }

  window.addEventListener('mousemove', move)
  window.addEventListener('mouseup', up)
}

async function confirmCrop() {
  const r = cropRect.value
  const info = cropping.value
  if (!r || !info || r.w < 8 || r.h < 8) {
    err.value = '请先在图上拖出一个选区'
    return
  }
  busy.value = true
  err.value = ''
  try {
    const img = document.getElementById('crop-stage').querySelector('img')
    const scaleX = img.naturalWidth / r.rect.width
    const scaleY = img.naturalHeight / r.rect.height
    const px = {
      x: Math.max(0, Math.round(r.x * scaleX)),
      y: Math.max(0, Math.round(r.y * scaleY)),
      w: Math.max(1, Math.round(r.w * scaleX)),
      h: Math.max(1, Math.round(r.h * scaleY)),
    }
    const canvas = document.createElement('canvas')
    canvas.width = px.w
    canvas.height = px.h
    const ctx = canvas.getContext('2d')
    ctx.drawImage(img, px.x, px.y, px.w, px.h, 0, 0, px.w, px.h)
    const dataUrl = canvas.toDataURL('image/jpeg', JPEG_QUALITY)

    const images = [...props.modelValue]
    const crops = [...props.crops]
    const record = { image: dataUrl, url: info.url, ...px }

    if (info.index >= 0 && info.index < images.length) {
      images[info.index] = dataUrl
      crops[info.index] = record
    } else {
      images.push(dataUrl)
      crops.push(record)
    }

    emit('update:modelValue', images)
    emit('update:crops', crops)
    cropping.value = null
    cropRect.value = null
  } catch (e) {
    fail(e)
  } finally {
    busy.value = false
  }
}

function cancelCrop() {
  cropping.value = null
  cropRect.value = null
}

const MAX_EDGE = 1600
const JPEG_QUALITY = 0.85
const MAX_BYTES = 1_000_000

async function compressToDataUrl(file) {
  if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) {
    throw new Error('只支持 PNG / JPEG / WebP 图片')
  }
  const bmp = await createImageBitmap(file)
  const scale = Math.min(1, MAX_EDGE / Math.max(bmp.width, bmp.height))
  const canvas = document.createElement('canvas')
  canvas.width = Math.max(1, Math.round(bmp.width * scale))
  canvas.height = Math.max(1, Math.round(bmp.height * scale))
  canvas.getContext('2d').drawImage(bmp, 0, 0, canvas.width, canvas.height)
  bmp.close?.()

  let dataUrl = canvas.toDataURL('image/jpeg', JPEG_QUALITY)
  if (dataUrl.length > MAX_BYTES) {
    dataUrl = canvas.toDataURL('image/jpeg', 0.6)
  }
  if (dataUrl.length > MAX_BYTES) {
    throw new Error('这张图压缩后仍超过 1 MB，请裁掉无关部分再上传')
  }
  return dataUrl
}

async function uploadLocal(ev) {
  const files = Array.from(ev.target.files || [])
  if (!files.length) return
  busy.value = true
  err.value = ''
  try {
    const urls = []
    for (const file of files) {
      urls.push(await compressToDataUrl(file))
    }
    emit('update:modelValue', [...props.modelValue, ...urls])
  } catch (e) {
    fail(e)
  } finally {
    busy.value = false
    ev.target.value = ''
  }
}

watch(() => props.questionId, () => {
  pages.value = []
  picked.value = []
  cropping.value = null
})

onBeforeUnmount(() => {
  cropping.value = null
})
</script>

<template>
  <div class="answer-images">
    <div class="f">
      <span>答案图</span>
      <button type="button" @click="toggle">
        {{ open ? '收起卷面图' : '从卷面选图' }}
      </button>
    </div>

    <div v-if="modelValue.length" class="thumbs">
      <div v-for="(u, i) in modelValue" :key="i" class="thumb">
        <img :src="u.startsWith('data:') ? u : '/api/images/' + u" alt="答案图" />
        <button type="button" class="del" @click="removeAt(i)">×</button>
        <button
          v-if="crops[i] && crops[i].url"
          type="button"
          class="adjust"
          title="调整裁切框"
          @click="startCrop(crops[i].url, i)"
        >调整</button>
      </div>
    </div>

    <div v-if="open" class="picker">
      <div v-if="loading">正在读取卷面图…</div>
      <div v-else-if="!pages.length" class="hint">
        这道题没有可用的卷面图（来源没有整页扫描图）。
      </div>
      <template v-else>
        <select v-if="pages.length > 1" v-model.number="activeSource" class="srcsel">
          <option v-for="(s, i) in pages" :key="i" :value="i">
            {{ s.book_title }} · 第 {{ s.question_no || '?' }} 题（{{ s.pages.length }} 页）
          </option>
        </select>

        <div class="pagelist">
          <div v-for="p in selectedSource.pages" :key="p.id" class="page">
            <img
              :src="p.url"
              :class="{ chosen: picked.includes(p.url) }"
              alt="卷面"
              @click="togglePick(p.url)"
            />
            <div class="pbar">
              <span>第 {{ p.page_no }} 页{{ picked.includes(p.url) ? ' · 已选' : '' }}</span>
              <button type="button" @click="startCrop(p.url)">裁切</button>
            </div>
          </div>
        </div>

        <div class="btnrow">
          <button type="button" class="primary" :disabled="!picked.length" @click="addPicked">
            加入已选（{{ picked.length }}）
          </button>
        </div>
      </template>

      <div class="f">
        <span>或本地文件</span>
        <input type="file" accept="image/*" multiple @change="uploadLocal" />
      </div>
    </div>

    <div v-if="cropping" class="cropmask">
      <div class="cropbox">
        <h3>裁切答案区域</h3>
        <div id="crop-stage" class="stage" @mousedown.prevent="beginDrag">
          <img :src="cropping.url" alt="待裁切" @load="onCropImgLoad" draggable="false" />
          <div
            v-if="cropRect"
            class="sel"
            :style="{ left: cropRect.x + 'px', top: cropRect.y + 'px',
                      width: cropRect.w + 'px', height: cropRect.h + 'px' }"
          ></div>
        </div>
        <p class="hint">在图上拖出一个矩形框，只保留框内内容。</p>
        <div class="btnrow">
          <button type="button" class="primary" :disabled="busy" @click="confirmCrop">
            裁好并加入
          </button>
          <button type="button" @click="cancelCrop">取消</button>
        </div>
      </div>
    </div>

    <div v-if="err" class="errbox">{{ err }}</div>
  </div>
</template>

<style scoped>
.answer-images .f { display: flex; align-items: center; gap: 8px; margin: 6px 0; }
.answer-images .f > span { min-width: 4.5em; }
.thumbs { display: flex; flex-wrap: wrap; gap: 8px; }
.thumb { position: relative; width: 96px; height: 96px; border: 1px solid #ddd; }
.thumb img { width: 100%; height: 100%; object-fit: cover; }
.thumb .del {
  position: absolute; top: -6px; right: -6px; width: 20px; height: 20px;
  border-radius: 50%; border: none; background: #c0392b; color: #fff;
  cursor: pointer; line-height: 1;
}
.thumb .adjust {
  position: absolute; left: 0; bottom: 0; width: 100%;
  border: none; background: rgba(45, 127, 249, .85); color: #fff;
  font-size: 11px; cursor: pointer; padding: 2px 0;
}
.picker { border: 1px solid #e2e2e2; padding: 10px; margin-top: 8px; }
.pagelist { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 8px; }
.page { width: 140px; }
.page img {
  width: 100%; border: 2px solid transparent; cursor: pointer; display: block;
}
.page img.chosen { border-color: #2d7ff9; }
.pbar { display: flex; justify-content: space-between; align-items: center; font-size: 12px; }
.cropmask {
  position: fixed; inset: 0; background: rgba(0, 0, 0, .55);
  display: flex; align-items: center; justify-content: center; z-index: 50;
}
.cropbox { background: #fff; padding: 16px; max-width: min(92vw, 900px); }
.stage { position: relative; max-height: 68vh; overflow: auto; cursor: crosshair; }
.stage img { display: block; max-width: 100%; user-select: none; }
.sel {
  position: absolute; border: 2px dashed #2d7ff9;
  background: rgba(45, 127, 249, .18); pointer-events: none;
}
.srcsel { margin-bottom: 8px; }
</style>
