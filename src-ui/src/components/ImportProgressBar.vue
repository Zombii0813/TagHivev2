<template>
  <!-- UI-08-18 直接复制进度条：非全部文件模式下拖入或粘贴时不弹窗，复制（剪切时移动）进当前目录，
       在文件浏览区底部显示进度与取消按钮 -->
  <div class="import-progress-bar" role="status">
    <span class="import-progress-bar-text">{{ label }}</span>
    <el-progress
      class="import-progress-bar-track"
      :percentage="percent"
      :stroke-width="6"
      :show-text="false"
    />
    <el-button size="small" text @click="emit('cancel')">取消</el-button>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  /** 正在复制还是移动 */
  mode: 'copy' | 'move'
  /** 已完成的项数 */
  done: number
  /** 总项数 */
  total: number
  /** 进度百分比（0–100） */
  percent: number
}>()

const emit = defineEmits<{ cancel: [] }>()

/** 「正在复制 3 / 10」；移动时「正在移动 1 / 2」 */
const label = computed(() => `正在${props.mode === 'move' ? '移动' : '复制'} ${props.done} / ${props.total}`)
</script>

<style scoped>
.import-progress-bar {
  position: absolute;
  left: 50%;
  bottom: 20px;
  transform: translateX(-50%);
  z-index: 11;
  display: flex;
  align-items: center;
  gap: 12px;
  width: min(420px, calc(100% - 32px));
  padding: 8px 8px 8px 16px;
  border: 1px solid var(--color-border);
  border-radius: 10px;
  background: var(--color-bg-primary);
  box-shadow: var(--shadow-md);
  animation: th-fade-in var(--motion-fast) var(--ease-out);
}

.import-progress-bar-text {
  flex-shrink: 0;
  font-size: 13px;
  color: var(--color-text-primary);
  font-variant-numeric: tabular-nums;
}

.import-progress-bar-track {
  flex: 1;
  min-width: 0;
}
</style>
