<template>
  <div class="app">
    <router-view />
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, watch } from 'vue'
import { wsClient } from './api/websocket'
import { useTagStore } from './stores/tags'
import { useAppStore } from './stores/app'
import { useFileStore } from './stores/files'
import { useLibraryStore } from './stores/library'

const appStore = useAppStore()
const fileStore = useFileStore()
const tagStore = useTagStore()
const libraryStore = useLibraryStore()
let refreshTimer: ReturnType<typeof setTimeout> | undefined
const changedPaths = new Set<string>()
let refreshAll = false
const refresh = (event?: { path?: string; destination?: string }) => {
  if (!event?.path) refreshAll = true
  else { changedPaths.add(event.path); if (event.destination) changedPaths.add(event.destination) }
  if (refreshTimer) return
  refreshTimer = setTimeout(() => {
    refreshTimer = undefined
    const paths = refreshAll ? undefined : [...changedPaths]
    changedPaths.clear(); refreshAll = false
    // 文件有增删改，媒体库的取值墙与计数随之过期；这里只作废缓存，
    // 文件清单由下面的 refreshChangedPaths 按各标签页的范围刷新
    libraryStore.invalidate()
    void fileStore.refreshChangedPaths(paths)
    // 标签树跟着当前标签页：工作区视角只在这个工作区有变化时重取，
    // 全局视图与媒体库视角（全部工作区的标签树）有变化就重取
    const tagRoot = fileStore.tagRootOf()
    const root = tagRoot?.replace(/\\/g, '/').toLowerCase()
    if (!paths || !root || paths.some(path => path.replace(/\\/g, '/').toLowerCase().startsWith(root + '/'))) {
      void tagStore.loadTags(tagRoot)
    }
  }, 500)
}
const unsubscribe = [
  wsClient.on<{ path?: string; destination?: string }>('file_changed', refresh),
  wsClient.on<{ path?: string; destination?: string }>('file_deleted', refresh),
  // 断线期间可能漏掉 libraries_changed：重连后把库清单重取一遍（清单还没取到时不动）
  wsClient.on('connected', () => { refresh(); void libraryStore.refreshLibraries() }),
  // 范围目录随目录的移动、删除被后端改写：重取库清单，停在媒体库里的标签页按新范围重载
  wsClient.on('libraries_changed', () => { void libraryStore.refreshLibraries() }),
]
watch(() => [...appStore.workspaces], paths => {
  wsClient.subscribeWorkspaces(paths)
  fileStore.markTabsDirty()
  refresh()
}, { immediate: true })
onUnmounted(() => {
  unsubscribe.forEach(off => off())
  if (refreshTimer) clearTimeout(refreshTimer)
  wsClient.disconnect()
})

onMounted(async () => {
  await tagStore.migrateLegacyTagOrders()
  await appStore.initialize()
  // 工作区列表就绪后剔除跨会话恢复出的死标签页（其工作区已被移除）。
  // 必须等 initialize 完成：在那之前 workspaces 为空，会把全部标签页误判为失效。
  fileStore.pruneInvalidTabs(appStore.workspaces)
})
</script>

<style>
* {
  margin: 0;
  padding: 0;
  box-sizing: border-box;
}

html, body, #app, .app {
  height: 100%;
  width: 100%;
  overflow: hidden;
}

body {
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif;
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
}
</style>
