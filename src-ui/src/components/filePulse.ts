// 文件区向它里面的卡片传递「闪一下」的对象。
//
// 卡片由 FileScrollerArea 渲染，中间隔着通用的滚动列表，不适合为此再加一串属性，
// 所以用 provide / inject：BrowserView 提供，FileCard、FileListItem、MediaCard 取用。
// 取用时给默认值 null：卡片单独渲染（测试、别处复用）时没有提供者，照常显示、只是不闪。

import type { InjectionKey, Ref } from 'vue'

/** 刚被定位到（UI-07 的「定位」、媒体库的「随便挑一部」）的文件 id，卡片据此闪一下；没有时为 null */
export const FILE_PULSE_KEY: InjectionKey<Ref<number | null>> = Symbol('file-pulse')
