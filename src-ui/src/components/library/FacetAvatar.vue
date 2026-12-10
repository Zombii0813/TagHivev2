<template>
  <!-- 人物的六边形头像：有头像图就显示图，没有就显示名字里的一两个字 -->
  <span class="facet-avatar" :style="avatarStyle">
    <i class="avatar-face">
      <img
        v-if="imageUrl && !imageFailed"
        :src="imageUrl"
        alt=""
        loading="lazy"
        draggable="false"
        @error="imageFailed = true"
      />
    </i>
    <b v-if="!imageUrl || imageFailed">{{ text }}</b>
  </span>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { thumbnailApi } from '../../api/thumbnails'
import { hueShift, initials } from '../../utils/libraryDisplay'

const props = defineProps<{
  /** 人物的名字 */
  name: string
  /** 头像图片的本地路径；没有时显示名字里的字 */
  coverPath?: string | null
  /** 六边形的高度（像素） */
  size: number
}>()

const imageFailed = ref(false)
watch(() => props.coverPath, () => { imageFailed.value = false })

const imageUrl = computed(() =>
  props.coverPath ? thumbnailApi.getThumbnailUrlByPath(props.coverPath, props.size > 64 ? 'medium' : 'small') : ''
)
const text = computed(() => initials(props.name))
const avatarStyle = computed(() => ({
  '--s': `${props.size}px`,
  // 同一个维度的人物共用维度颜色，按名字偏转一点色相，墙上才不会一片同色
  '--hr': `${hueShift(props.name)}deg`,
}))
</script>

<style scoped>
/* 颜色取自外层的 --fc（所在维度的颜色） */
.facet-avatar {
  position: relative;
  flex-shrink: 0;
  width: calc(var(--s) * 0.866);
  height: var(--s);
  display: grid;
  place-items: center;
  transition: scale var(--motion-base) var(--ease-spring);
}

.facet-avatar::before,
.avatar-face {
  content: '';
  position: absolute;
  clip-path: polygon(50% 0, 100% 25%, 100% 75%, 50% 100%, 0 75%, 0 25%);
}

.facet-avatar::before {
  inset: 0;
  background: color-mix(in srgb, var(--fc, var(--color-accent)) 30%, transparent);
}

.avatar-face {
  inset: max(2px, calc(var(--s) * 0.035));
  overflow: hidden;
  background: linear-gradient(
    160deg,
    color-mix(in srgb, var(--fc, var(--color-accent)) 78%, #fff) 0%,
    color-mix(in srgb, var(--fc, var(--color-accent)) 72%, #000) 100%
  );
  filter: hue-rotate(var(--hr, 0deg));
}

.avatar-face img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
  /* 照片不跟着底色一起偏色 */
  filter: hue-rotate(calc(var(--hr, 0deg) * -1));
}

.facet-avatar b {
  position: relative;
  color: #fff;
  font-size: calc(var(--s) * 0.23);
  font-weight: 700;
  letter-spacing: 0.04em;
  text-shadow: 0 1px 3px rgba(0, 0, 0, 0.25);
}
</style>
