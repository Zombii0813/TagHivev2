<template>
  <div
    class="file-list-item"
    :class="{ selected, 'pick-pulse': pulsing }"
  >
    <el-icon class="icon" :size="24">
      <Picture v-if="file.type === 'image'" />
      <Document v-else-if="file.type === 'doc'" />
      <VideoCamera v-else-if="file.type === 'video'" />
      <Headset v-else-if="file.type === 'audio'" />
      <Folder v-else />
    </el-icon>
    
    <div class="info">
      <div class="name">{{ file.name }}</div>
      <div class="path">{{ file.path }}</div>
    </div>
    
    <div class="tags">
      <span
        v-for="tag in tagsInfo"
        :key="tag.id"
        class="tag-chip"
        :style="{ backgroundColor: tag.color + '20', color: tag.color }"
      >
        {{ tag.name }}
      </span>
    </div>
    
    <div class="meta">
      <span class="size">{{ formatSize(file.size) }}</span>
      <span class="date">{{ formatDate(file.modified_at) }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { Picture, Document, VideoCamera, Headset, Folder } from '@element-plus/icons-vue'
import { useFileStore } from '../stores/files'
import { useTagStore } from '../stores/tags'
import type { FileItem } from '../types'
import { computed, inject } from 'vue'
import { FILE_PULSE_KEY } from './filePulse'

const props = defineProps<{
  file: FileItem
  selected: boolean
}>()

const tagStore = useTagStore()
const fileStore = useFileStore()

// 刚被定位到的那一行（UI-07 的「定位」、媒体库的「随便挑一部」）闪一下
const pulseId = inject(FILE_PULSE_KEY, null)
const pulsing = computed(() => pulseId?.value === props.file.id)

// 缓存标签信息，避免重复计算。
// 媒体库与工作区分开浏览：工作区视角（含全局视图）不显示属于媒体库的标签（维度与取值），
// 判定用 store 上缓存的 libraryTagIds；媒体库视角的列表照原样显示全部标签
const tagsInfo = computed(() => {
  const tagIds = fileStore.browseMode === 'library'
    ? props.file.tag_ids
    : tagStore.withoutLibraryTags(props.file.tag_ids)
  return tagIds.map(tagId => {
    const tag = tagStore.getTagById(tagId)
    return {
      id: tagId,
      name: tag?.name || 'Unknown',
      color: tag?.color || '#ccc'
    }
  })
})

function formatSize(bytes: number): string {
  if (bytes === 0) return '0 B'
  const k = 1024
  const sizes = ['B', 'KB', 'MB', 'GB']
  const i = Math.floor(Math.log(bytes) / Math.log(k))
  return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i]
}

function formatDate(timestamp: number | undefined): string {
  if (!timestamp) return '-'
  return new Date(timestamp * 1000).toLocaleDateString()
}
</script>

<style scoped>
/* 行盒子约束在 RecycleScroller 固定的 48px 行高内（紧凑密度常驻：40px 行盒 + 上下各 4px 外边距），
   通过上下外边距在相邻行高亮之间留出间隙、左右外边距做内嵌，
   配合圆角让选中/悬停高亮完整落在自身条目范围内，避免相邻高亮贴合重叠。
   紧凑数值直接写在 scoped 基础值里：BrowserView 是懒加载分包，全局前缀规则会被后加载的 scoped 规则盖掉。 */
.file-list-item {
  display: flex;
  align-items: center;
  gap: 12px;
  box-sizing: border-box;
  height: 40px;
  margin: 4px 8px;
  padding: 3px 12px;
  border-radius: 8px;
  cursor: pointer;
  transition: background 0.2s ease;
}

.file-list-item:hover {
  background: var(--color-bg-secondary);
}

.file-list-item.selected {
  background: var(--color-accent-light);
  box-shadow: inset 0 0 0 1px var(--color-accent);
}

/* 刚被定位到的那一行闪一下：底色与内描边加深后落回原样，行不缩放（上下只有 4px 间隙）。
   只写起始帧，结束时落回这一行当时的样式（选中或未选中） */
.file-list-item.pick-pulse {
  animation: list-pick-pulse 900ms var(--ease-out);
}

@keyframes list-pick-pulse {
  0%, 35% {
    background: color-mix(in srgb, var(--color-accent) 26%, transparent);
    box-shadow: inset 0 0 0 2px var(--color-accent);
  }
}

/* 减少动态效果时动画被全局规则压掉（index.css），改用静态的加深底色与粗描边，随类名保留约 1 秒
   （被定位的行本来就是选中的，只加粗描边分辨不出来） */
@media (prefers-reduced-motion: reduce) {
  .file-list-item.pick-pulse {
    background: color-mix(in srgb, var(--color-accent) 26%, transparent);
    box-shadow: inset 0 0 0 2px var(--color-accent);
  }
}

.icon {
  color: var(--color-text-tertiary);
  flex-shrink: 0;
}

.info {
  flex: 1;
  min-width: 0;
}

/* 文件名与路径两行收紧行高，落在 34px 内容区内 */
.name {
  font-size: 14px;
  line-height: 1.25;
  color: var(--color-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.path {
  font-size: 12px;
  line-height: 1.25;
  color: var(--color-text-tertiary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  margin-top: 1px;
}

/* 标签多到换行时裁掉超出行盒的部分，避免压到相邻行 */
.tags {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
  max-height: 100%;
  overflow: hidden;
}

.tag-chip {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 10px;
}

.meta {
  display: flex;
  gap: 16px;
  font-size: 12px;
  color: var(--color-text-secondary);
  flex-shrink: 0;
}
</style>
