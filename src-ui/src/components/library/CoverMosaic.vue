<template>
  <!-- 分类的封面（3:4）：指定了封面图就用它（填满），否则拿最多四个文件的缩略图拼一张。
       拼图的每一格以图片中心为准填满格子，多出的部分裁掉，不留边；
       缩略图还没生成时格子保持等待，生成好之后自动换上（ThumbnailImage） -->
  <span class="cover-mosaic" :class="custom ? 'custom' : `n${cells.length}`">
    <template v-if="custom">
      <img
        v-if="!customFailed"
        :key="customUrl"
        :src="customUrl"
        alt=""
        loading="lazy"
        draggable="false"
        @error="customFailed = true"
      />
    </template>
    <i v-for="file in cells" v-else :key="file.id">
      <ThumbnailImage :file="file" size="medium-fit" />
    </i>
  </span>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { thumbnailApi } from '../../api/thumbnails'
import type { ThumbnailSource } from '../../types'
import ThumbnailImage from '../ThumbnailImage.vue'

const props = defineProps<{
  /** 拼图用的文件，只取前四个 */
  files: ThumbnailSource[]
  /** 指定的封面图路径；有它就不拼图 */
  coverPath?: string | null
}>()

const custom = computed(() => !!props.coverPath)
const customUrl = computed(() =>
  props.coverPath ? thumbnailApi.getThumbnailUrlByPath(props.coverPath, 'large-fit') : ''
)
// 封面图载入失败时露出底色；换了封面图后重新尝试
const customFailed = ref(false)
watch(customUrl, () => { customFailed.value = false })

const cells = computed(() => (props.coverPath ? [] : props.files.slice(0, 4)))
</script>

<style scoped>
.cover-mosaic {
  aspect-ratio: 3 / 4;
  display: grid;
  gap: 2px;
  grid-template: 1fr 1fr / 1fr 1fr;
  border-radius: var(--radius-md);
  overflow: hidden;
  /* 格子之间的缝与没有图时的底色 */
  background: var(--color-bg-tertiary);
}

.cover-mosaic i {
  min-width: 0;
  min-height: 0;
}

/* 拼图格子：图片填满格子、居中裁剪（ThumbnailImage 默认 object-fit: cover） */
.cover-mosaic i :deep(.thumb-image) {
  width: 100%;
  height: 100%;
}

/* 指定的封面图：已按 3:4 裁好，填满 */
.cover-mosaic.custom {
  display: block;
}

.cover-mosaic.custom img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.cover-mosaic.n0,
.cover-mosaic.n1 {
  grid-template: 1fr / 1fr;
}

/* 两张上下排：竖的封面里每格接近 3:2，横的画面不会缩得太小 */
.cover-mosaic.n2 {
  grid-template: 1fr 1fr / 1fr;
}

.cover-mosaic.n3 i:first-child {
  grid-column: span 2;
}
</style>
