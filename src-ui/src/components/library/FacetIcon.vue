<template>
  <!-- 浏览维度的统一图标：不看标签自己设的 emoji 图标，也不分人物或分类，所有维度一个样，
       只用维度颜色着色。全站画维度图标都走这里，避免各处各写一份又走样 -->
  <span class="facet-icon" :style="{ '--facet-color': color || 'var(--color-accent)' }" aria-hidden="true">
    <el-icon :size="size"><Files /></el-icon>
  </span>
</template>

<script setup lang="ts">
import { Files } from '@element-plus/icons-vue'

withDefaults(defineProps<{
  /** 维度的颜色；没有时用主题强调色 */
  color?: string | null
  /** 图标边长（像素） */
  size?: number
}>(), { color: null, size: 15 })
</script>

<style scoped>
/* 根元素用 span 而不是直接用 el-icon：父组件 scoped 样式给它设宽度时不受组件嵌套影响 */
.facet-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  line-height: 1;
  /* 标签色可能很浅：往文字色里混一点，浅色、深色主题下都看得清 */
  color: color-mix(in srgb, var(--facet-color) 78%, var(--color-text-primary));
}
</style>
