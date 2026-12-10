<template>
  <div class="app-menu-bar">
    <el-dropdown
      v-for="menu in menus"
      :key="menu.label"
      trigger="click"
      placement="bottom-start"
      popper-class="app-menu-bar-popper"
      @command="handleCommand"
    >
      <span class="menu-trigger">{{ menu.label }}</span>
      <template #dropdown>
        <el-dropdown-menu>
          <template v-for="item in menu.items" :key="item.command || item.divided">
            <el-dropdown-item
              v-if="item.divided"
              divided
              disabled
              class="menu-section-divider"
            >
              <span class="menu-section-label">{{ item.label }}</span>
            </el-dropdown-item>
            <el-dropdown-item
              v-else
              :command="item.command"
              :disabled="item.disabled"
            >
              <el-icon v-if="item.icon" class="menu-item-icon">
                <component :is="item.icon" />
              </el-icon>
              <span>{{ item.label }}</span>
              <span v-if="item.shortcut" class="menu-item-shortcut">{{ item.shortcut }}</span>
            </el-dropdown-item>
          </template>
        </el-dropdown-menu>
      </template>
    </el-dropdown>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import {
  FolderAdd,
  Refresh,
  Download,
  Setting,
  Document,
  Search,
  CollectionTag,
  QuestionFilled,
  InfoFilled,
  SwitchButton,
  Brush,
} from '@element-plus/icons-vue'

interface MenuItem {
  label: string
  command?: string
  icon?: any
  shortcut?: string
  disabled?: boolean
  divided?: boolean
}

interface MenuGroup {
  label: string
  items: MenuItem[]
}

const emit = defineEmits<{
  (e: 'command', command: string): void
}>()

const menus = computed<MenuGroup[]>(() => [
  {
    label: '文件',
    items: [
      { label: '添加工作区', command: 'file:add-workspace', icon: FolderAdd },
      { label: '重新扫描当前工作区', command: 'file:rescan', icon: Refresh },
      { divided: true, label: '导入 / 导出' },
      { label: '导入标签包…', command: 'file:import-tags', icon: Download },
      { label: '导出标签包…', command: 'file:export-tags', icon: Document },
      { divided: true, label: '会话' },
      { label: '退出', command: 'file:exit', icon: SwitchButton },
    ],
  },
  {
    label: '编辑',
    items: [
      { label: '查找文件', command: 'edit:focus-search', icon: Search, shortcut: 'Ctrl+F' },
      { label: '管理标签', command: 'edit:manage-tags', icon: CollectionTag },
      { divided: true, label: '选择' },
      { label: '全选已加载文件', command: 'edit:select-all', shortcut: 'Ctrl+A' },
      { label: '清除选择', command: 'edit:clear-selection' },
    ],
  },
  {
    label: '工具',
    items: [
      { label: '查看日志…', command: 'tools:view-logs', icon: Document },
      { label: '打开数据目录', command: 'tools:open-data-dir', icon: FolderAdd, disabled: true },
      { label: '整理浏览维度数据…', command: 'tools:tidy-facets', icon: Brush },
      { divided: true, label: '系统' },
      { label: '设置', command: 'tools:settings', icon: Setting },
    ],
  },
  {
    label: '帮助',
    items: [
      { label: '使用文档', command: 'help:docs', icon: QuestionFilled, disabled: true },
      { label: '反馈问题', command: 'help:feedback', icon: QuestionFilled, disabled: true },
      { divided: true, label: '关于' },
      { label: '关于 TagHive', command: 'help:about', icon: InfoFilled },
    ],
  },
])

function handleCommand(command: string) {
  emit('command', command)
}
</script>

<style scoped>
.app-menu-bar {
  display: flex;
  align-items: center;
  gap: 2px;
  height: 32px;
  padding: 0 8px;
  background: var(--color-bg-primary);
  border-bottom: 1px solid var(--color-border);
  flex-shrink: 0;
  user-select: none;
  -webkit-app-region: drag;
}

.menu-trigger {
  display: inline-flex;
  align-items: center;
  height: 24px;
  padding: 0 10px;
  border-radius: 4px;
  font-size: 13px;
  color: var(--color-text-primary);
  cursor: default;
  transition: background-color 0.15s;
  -webkit-app-region: no-drag;
}

.menu-trigger:hover {
  background: var(--color-bg-secondary);
}

.menu-trigger:focus,
.menu-trigger:active {
  background: var(--color-primary-light, var(--color-bg-tertiary));
  outline: none;
}

.menu-item-icon {
  margin-right: 8px;
  font-size: 14px;
}

.menu-item-shortcut {
  margin-left: auto;
  padding-left: 16px;
  font-size: 12px;
  color: var(--color-text-secondary);
}

.menu-section-label {
  font-size: 11px;
  color: var(--color-text-secondary);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
</style>

<style>
/* 限定在 AppMenuBar 弹层（popper-class="app-menu-bar-popper"）内 */

/* 可用项 + 分组分隔标题：默认箭头光标 */
.app-menu-bar-popper .el-dropdown-menu__item:not(.is-disabled),
.app-menu-bar-popper .el-dropdown-menu__item.menu-section-divider {
  cursor: default !important;
}

/* 真正禁用的菜单项保留禁止图标；分组标题虽然带 is-disabled 但通过自定义类排除 */
.app-menu-bar-popper .el-dropdown-menu__item.is-disabled:not(.menu-section-divider) {
  cursor: not-allowed !important;
}

/* 取消鼠标移出后焦点态仍然高亮：只在"未 hover"时清零 focus 背景，避免覆盖 :hover 的高亮 */
.app-menu-bar-popper .el-dropdown-menu__item:focus:not(:hover),
.app-menu-bar-popper .el-dropdown-menu__item:focus-visible:not(:hover) {
  background-color: transparent !important;
  color: inherit !important;
  outline: none !important;
}

.app-menu-bar-popper .el-dropdown-menu__item:not(.is-disabled):hover {
  background-color: var(--el-color-primary, #409eff) !important;
  color: #ffffff !important;
}

.app-menu-bar-popper .el-dropdown-menu__item:not(.is-disabled):hover .menu-item-shortcut,
.app-menu-bar-popper .el-dropdown-menu__item:not(.is-disabled):hover .menu-item-icon {
  color: rgba(255, 255, 255, 0.88) !important;
}
</style>
