<template>
  <Teleport to="body">
    <!--
      hc-float: 固定定位，transform 控制位置
      内容：图标 + SVG 蜂巢（直接裸露，无面板背景）
    -->
    <div
      ref="floatRef"
      class="hc-float"
      :class="{ expanded: isExpanded, dragging: isDragging }"
      :style="floatStyle"
    >
      <!-- 图标（始终可见，可拖拽）：裸六边形，无背景方框 -->
      <div class="hc-icon" @mousedown.left.prevent="startDrag" @mouseenter="onEnter" @mouseleave="onLeave" @dragenter="onDragEnter" @dragover="onDragEnter" @contextmenu.prevent.stop="handleIconCtx">
        <svg
          :viewBox="`${-R-2} ${-R-2} ${(R+2)*2} ${(R+2)*2}`"
          :width="ICON_W + 4"
          :height="ICON_H + 4"
          class="hc-icon-svg"
          style="overflow:visible"
        >
          <defs>
            <filter id="hc-icon-glass" x="-20%" y="-20%" width="140%" height="140%" color-interpolation-filters="sRGB">
              <feGaussianBlur in="SourceGraphic" stdDeviation="5" result="blur"/>
              <feComposite in="SourceGraphic" in2="blur" operator="over"/>
            </filter>
          </defs>
          <!-- 脉冲波纹（悬停时） -->
          <circle v-if="isExpanded" class="hc-ripple r1" cx="0" cy="0" :r="R * 0.8"/>
          <circle v-if="isExpanded" class="hc-ripple r2" cx="0" cy="0" :r="R * 0.8"/>
          <!-- 毛玻璃底层 -->
          <polygon :points="hexPts(R - 1)" class="hc-icon-glass" filter="url(#hc-icon-glass)"/>
          <!-- 半透明色彩层 -->
          <polygon :points="hexPts(R - 1)" class="hc-icon-poly"/>
          <!-- 文字标签 -->
          <text class="hc-icon-txt" text-anchor="middle" dy="5">{{ iconLabel }}</text>
        </svg>
        <!-- 返回上级徽章（有上级时显示） -->
        <div
          v-if="canGoBack"
          class="hc-back-badge"
          title="返回上级"
          @mousedown.stop
          @click.stop="goBack"
        >↩</div>
      </div>

      <!-- 蜂巢 SVG（展开时，以图标为原点向外扩散） -->
      <svg
        v-if="isExpanded && !loading && visibleNodes.length > 0"
        class="hc-scene"
        :style="sceneStyle"
        :viewBox="sceneViewBox"
        :width="sceneW"
        :height="sceneH"
        @click.self.stop
        @mouseenter="onEnter"
        @mouseleave="onLeave"
      >
        <!-- 毛玻璃滤镜定义 -->
        <defs>
          <filter id="hc-glass" x="-20%" y="-20%" width="140%" height="140%" color-interpolation-filters="sRGB">
            <feGaussianBlur in="SourceGraphic" stdDeviation="6" result="blur"/>
            <feComposite in="SourceGraphic" in2="blur" operator="over"/>
          </filter>
        </defs>

<!-- 节点 -->
        <g
          v-for="node in visibleNodes"
          :key="node.path"
          :transform="`translate(${node.cx},${node.cy})`"
        >
          <g
            class="hc-node-g"
            :class="{
              'is-ring2': node.ring === 2,
              'is-page-btn': node.type === 'prev' || node.type === 'next',
              'is-page-inactive': (node.type === 'prev' || node.type === 'next') && node.parentPath !== 'active',
              'is-selected': selectedPath === node.path,
              'is-drop-active': dropActivePath === node.path,
            }"
            :style="{ animationDelay: `${node.ring * 60}ms` }"
            @mouseenter="startScroll"
            @mouseleave="stopScroll"
            @click.stop="handleClick(node)"
            @contextmenu.prevent.stop="handleCtx(node, $event)"
            @dragover="onNodeDragOver(node, $event)"
            @dragleave="onNodeDragLeave(node)"
            @drop="onNodeDrop(node, $event)"
          >
            <!-- 毛玻璃底层（模糊背景） -->
            <polygon
              :points="hexPts(node.r)"
              class="hc-hex-glass"
              :class="{ 'glass-selected': selectedPath === node.path }"
              :style="hexFillStyle(node)"
              filter="url(#hc-glass)"
            />
            <!-- 填色层（半透明，叠在模糊层上方） -->
            <polygon
              :points="hexPts(node.r)"
              class="hc-hex-fill"
              :class="{ 'fill-selected': selectedPath === node.path }"
              :style="hexFillStyle(node)"
            />
            <!-- 描边层 -->
            <polygon
              :points="hexPts(node.r)"
              class="hc-hex-stroke"
              :class="{ 'stroke-selected': selectedPath === node.path }"
            />
            <!-- 翻页按钮：仅显示箭头符号 -->
            <text v-if="node.type === 'prev' || node.type === 'next'"
              class="hc-page-arrow" text-anchor="middle" dy="6">{{ node.shortName }}</text>
            <!-- 普通节点：foreignObject 内嵌 HTML 文字 -->
            <template v-else>
              <!-- 名称（支持 overflow ellipsis + 悬停滚动） -->
              <foreignObject
                :x="-node.r * 0.78"
                :y="-node.r * 0.38"
                :width="node.r * 1.56"
                :height="node.r * 0.46"
                style="overflow: visible"
              >
                <div
                  class="hc-label-wrap"
                  :class="{ 'hc-label-sm': node.ring === 2 }"
                >
                  <span class="hc-label-text">{{ node.name }}</span>
                </div>
              </foreignObject>
              <!-- 文件数 -->
              <text class="hc-cnt" text-anchor="middle" :dy="node.r * 0.42">{{ node.file_count }}</text>
              <!-- 有子目录指示点 -->
              <circle v-if="node.hasChildren" class="hc-dot" cx="0" :cy="node.r * 0.58" r="3"/>
            </template>
          </g>
        </g>
      </svg>

      <!-- 加载动画（展开中） -->
      <div v-if="isExpanded && loading" class="hc-loading-hint">
        <el-icon class="hc-spin"><Loading /></el-icon>
      </div>
    </div>
  </Teleport>

  <!-- 右键菜单 -->
  <el-popover
    :visible="ctxVisible"
    :virtual-ref="ctxAnchorEl"
    virtual-triggering
    trigger="contextmenu"
    placement="bottom-start"
    :width="148"
    popper-class="context-menu-popover"
    @update:visible="(v:boolean)=>{ if(!v){ ctxVisible=false; if(!showDlg) unlockExpanded() } }"
  >
    <div class="context-menu">
      <div class="context-menu-item" @click="openCreateDlg">
        <el-icon><FolderAdd /></el-icon>
        <span>新建子目录</span>
      </div>
      <div v-if="!isCtxNodeRoot" class="context-menu-item" @click="emitFolderOp('move')">
        <el-icon><FolderOpened /></el-icon>
        <span>移动到...</span>
      </div>
      <div v-if="!isCtxNodeRoot" class="context-menu-item" @click="emitFolderOp('copy')">
        <el-icon><CopyDocument /></el-icon>
        <span>复制到...</span>
      </div>
      <div class="context-menu-item context-menu-item--danger" @click="openDeleteDlg">
        <el-icon><Delete /></el-icon>
        <span>{{ isCtxNodeRoot ? '删除工作区' : '删除目录' }}</span>
      </div>
    </div>
  </el-popover>

  <el-dialog v-model="showDlg" title="新建子目录" width="400px" append-to-body destroy-on-close
    @open="lockExpanded" @closed="unlockExpanded">
    <div class="create-hint">在 <strong>{{ ctxNode?.name }}</strong> 下创建</div>
    <el-input v-model="newName" placeholder="输入目录名称" maxlength="80" clearable style="margin-top:12px" @keyup.enter="confirmCreate"/>
    <template #footer>
      <el-button @click="showDlg=false">取消</el-button>
      <el-button type="primary" :loading="creating" :disabled="!newName.trim()" @click="confirmCreate">创建</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted, onUnmounted, nextTick } from 'vue'
import { Loading, FolderAdd, Delete, FolderOpened, CopyDocument } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { invoke } from '@tauri-apps/api/core'
import { folderApi } from '../api/folders'
import { wsClient } from '../api/websocket'
import { useAppStore } from '../stores/app'
import { useFileStore } from '../stores/files'
import { useLibraryStore } from '../stores/library'
import { hasItemDrag, getItemDrag, itemDropEffect } from '../utils/dragItems'
import { isPathWithin } from '../utils/libraryDisplay'
import type { FolderNode } from '../types'

// ─── Props & Emits ────────────────────────────────────────────
const props = defineProps<{
  rootPath?: string | null
  workspaces?: string[]
  boundary?: HTMLElement | null   // 拖拽边界容器（文件列表区域）
  /**
   * 外部当前浏览目录（来自当前标签页）。
   *
   * 本组件 teleport 到 body 且不随标签页切换重新挂载，navStack 只在 loadAll
   * 里初始化一次，因此必须由外部驱动同步：切换标签页时目录变了但组件不会
   * 自行感知，蜂巢会一直停在上一个标签页的层级。
   */
  currentPath?: string
}>()

const emit = defineEmits<{
  select: [path: string, wsPath?: string]
  'workspace-removed': [wsPath: string]
  'switch-workspace': [wsPath: string]
  'folder-op': [payload: { mode: 'move' | 'copy'; path: string; wsPath: string }]
  'item-drop': [payload: { targetPath: string; targetWs: string; copy: boolean }]
}>()

const appStore = useAppStore()
const fileStore = useFileStore()
const libraryStore = useLibraryStore()

// ─── 几何 ─────────────────────────────────────────────────────
const R    = 45          // 六边形外接圆半径（+25%，原36）
const GAP  = 4           // 间距
const STEP = R * 2 + GAP // 相邻中心距

// 图标六边形尺寸（与蜂巢中心节点同尺寸，直接裸露无背景）
const ICON_R = R         // 图标六边形半径与节点一致
const ICON_W = ICON_R * 2
const ICON_H = ICON_R * Math.sqrt(3)

function makePts(r: number) {
  return Array.from({length:6},(_,i)=>{
    const a = (Math.PI/3)*i - Math.PI/2
    return `${(r*Math.cos(a)).toFixed(2)},${(r*Math.sin(a)).toFixed(2)}`
  }).join(' ')
}
// 动态生成任意半径的六边形顶点字符串
function hexPts(r: number) { return makePts(r) }


// ─── 类型 ─────────────────────────────────────────────────────
type NodeType = 'normal' | 'prev' | 'next'
interface HcNode {
  path:string; name:string; shortName:string
  file_count:number; hasChildren:boolean; children:FolderNode[]
  cx:number; cy:number; ring:number
  isCenter:boolean; isChild:boolean
  wsIndex:number; wsPath:string
  type: NodeType
  r: number  // 实际渲染半径（ring-2 缩小）
  parentPath?: string  // ring-2 节点的父节点路径（用于 navStack）
}
interface StackEntry { node:FolderNode; wsPath:string }
interface Crumb { name:string; path:string; wsPath:string }

// ─── 状态 ─────────────────────────────────────────────────────
const loading     = ref(false)
const wsTreeMap   = ref<Map<string,FolderNode>>(new Map())
const navStack    = ref<StackEntry[]>([])
const selectedPath = ref('')
const pageOffset  = ref(0)   // 分页：当前页起始索引
const PAGE_SIZE   = 12       // 每页最多12个子节点（ring-1 有6个槽 + ring-2 外圈的12个方向）

// 展开/收起：用 document mousemove 检测鼠标是否在浮层任意子元素范围内
const isExpanded = ref(false)
let leaveTimer: ReturnType<typeof setTimeout>|null = null
let unsubFolderChanged: (() => void) | null = null

// ─── 拖拽（限制在 boundary 内） ───────────────────────────────
const floatRef   = ref<HTMLElement>()
const isDragging = ref(false)
const posX = ref(-9999)
const posY = ref(-9999)
const posInitialized = ref(false)

const floatStyle = computed(() => ({
  transform: `translate(${posX.value}px, ${posY.value}px)`,
  visibility: (posInitialized.value ? 'visible' : 'hidden') as 'visible' | 'hidden',
}))

function onEnter() {
  if (leaveTimer) { clearTimeout(leaveTimer); leaveTimer = null }
  isExpanded.value = true
}
// 拖拽悬停到图标上时展开蜂巢，让节点可作为放置目标
function onDragEnter(event: DragEvent) {
  if (!hasItemDrag(event) && !getItemDrag()) return
  if (leaveTimer) { clearTimeout(leaveTimer); leaveTimer = null }
  isExpanded.value = true
}
function onLeave() {
  if (expandLocked.value) return  // 弹窗/菜单打开时不收起
  leaveTimer = setTimeout(() => { isExpanded.value = false }, 280)
}

// 锁定展开：弹窗打开期间阻止 onLeave 收起蜂巢
const expandLocked = ref(false)
function lockExpanded() {
  expandLocked.value = true
  isExpanded.value = true
  if (leaveTimer) { clearTimeout(leaveTimer); leaveTimer = null }
}
function unlockExpanded() {
  expandLocked.value = false
}

function clampToBoundary(x: number, y: number) {
  const el = props.boundary
  if (!el) return { x, y }
  const rect = el.getBoundingClientRect()
  const cx = Math.max(rect.left, Math.min(x, rect.right  - ICON_W))
  const cy = Math.max(rect.top,  Math.min(y, rect.bottom - ICON_H))
  return { x: cx, y: cy }
}

function startDrag(e: MouseEvent) {
  isDragging.value = true
  isExpanded.value = false

  const ox = e.clientX - posX.value
  const oy = e.clientY - posY.value

  function onMove(ev: MouseEvent) {
    const { x, y } = clampToBoundary(ev.clientX - ox, ev.clientY - oy)
    posX.value = x; posY.value = y
  }
  function onUp() {
    isDragging.value = false
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
  }
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}

// ─── 图标标签 ─────────────────────────────────────────────────
function lastName(p:string) { return p.split(/[/\\]/).filter(Boolean).pop() || p }
function truncate(s:string, n:number) { return s.length>n ? s.slice(0,n-1)+'…' : s }

const iconLabel = computed(() => {
  if (!navStack.value.length) return '⬡'
  const top = navStack.value[navStack.value.length-1]
  return truncate(lastName(top.node.path||top.node.name), 3)
})

// 面包屑（面板里用不到了，但保留供未来使用）
const breadcrumbs = computed<Crumb[]>(() =>
  navStack.value.map(e=>({ name:lastName(e.node.path||e.node.name), path:e.node.path, wsPath:e.wsPath }))
)
// eslint-disable-next-line @typescript-eslint/no-unused-vars
void breadcrumbs  // 抑制未使用警告

// ─── 蜂巢场景：SVG 位置相对 icon 中心偏移，并感知边界 ──────────
const PAD = R + 8

// 边界感知偏移：计算将蜂巢整体平移多少才能不溢出边界
const bounds = computed(() => {
  if (!visibleNodes.value.length) return { minX:0, maxX:0, minY:0, maxY:0 }
  let minX=Infinity, maxX=-Infinity, minY=Infinity, maxY=-Infinity
  for (const n of visibleNodes.value) {
    minX=Math.min(minX,n.cx-R); maxX=Math.max(maxX,n.cx+R)
    minY=Math.min(minY,n.cy-R); maxY=Math.max(maxY,n.cy+R)
  }
  return { minX:minX-PAD, maxX:maxX+PAD, minY:minY-PAD, maxY:maxY+PAD }
})

const sceneW = computed(() => bounds.value.maxX - bounds.value.minX)
const sceneH = computed(() => bounds.value.maxY - bounds.value.minY)

const sceneViewBox = computed(() => {
  const b = bounds.value
  return `${b.minX} ${b.minY} ${b.maxX-b.minX} ${b.maxY-b.minY}`
})

// SVG 左上角相对 hc-float 的偏移：让 SVG 坐标(0,0) 始终对准图标中心
// 边界感知完全由 BFS 的 slotMargin 负责，此处不做额外平移
const sceneStyle = computed(() => {
  const b = bounds.value
  const icx = ICON_W / 2
  const icy = ICON_H / 2
  return {
    left: `${icx + b.minX}px`,
    top:  `${icy + b.minY}px`,
  }
})


// ─── 几何辅助 ─────────────────────────────────────────────────
// 六边形轴坐标系的6个相邻方向（pointy-top）
const DIRS6: [number,number][] = [[1,-1],[1,0],[0,1],[-1,1],[-1,0],[0,-1]]

// 轴坐标 key（整数，无浮点误差）
function axKey(q: number, r: number): string { return `${q},${r}` }

// 轴坐标 → 像素（相对 SVG 原点，即图标中心）
function axialPx(q: number, r: number): {x:number, y:number} {
  return { x: STEP*(q + r*0.5), y: STEP*(r*Math.sqrt(3)/2) }
}

// 某轴坐标位置的节点在边界内的富裕距离（越大越安全，负值=溢出）
function slotMargin(q: number, r: number): number {
  const el = props.boundary
  if (!el) return Infinity
  const br = el.getBoundingClientRect()
  const icx = posX.value + ICON_W / 2
  const icy = posY.value + ICON_H / 2
  const margin = R + 4
  const px = axialPx(q, r)
  const sx = icx + px.x
  const sy = icy + px.y
  return Math.min(sx - margin - br.left, br.right - (sx + margin),
                  sy - margin - br.top,  br.bottom - (sy + margin))
}

// ─── BFS 槽位生成：从中心(0,0)向外波浪扩散，保证结构连续 ──────
// 返回按扩散顺序排列的轴坐标列表（已剔除中心自身）
// 策略：同一波内优先选边界内的格子（margin >= 0）；边界外的格子不放节点，
// 但仍加入 frontier 继续向外探索，从而能绕过边缘找到更内侧的格子
function bfsSlots(maxSlots: number): {q:number, r:number}[] {
  const result: {q:number, r:number}[] = []
  // seen：防止同一格子重复进入候选队列
  const seen = new Set<string>()
  seen.add(axKey(0, 0))

  let frontier: {q:number, r:number}[] = [{q:0, r:0}]

  while (result.length < maxSlots && frontier.length > 0) {
    const candidates: {q:number, r:number, margin:number}[] = []
    for (const {q, r} of frontier) {
      for (const [dq, dr] of DIRS6) {
        const nq = q + dq, nr = r + dr
        const k = axKey(nq, nr)
        if (!seen.has(k)) {
          seen.add(k)
          candidates.push({ q: nq, r: nr, margin: slotMargin(nq, nr) })
        }
      }
    }
    // 同一波内按 margin 降序：边界内(margin>=0)在前，边界外在后
    candidates.sort((a, b) => b.margin - a.margin)

    // 下一波的 frontier 包含本波所有候选格（无论是否在边界内，都继续扩散）
    frontier = candidates.map(c => ({ q: c.q, r: c.r }))

    // 只把边界内的格子放入 result；边界外的跳过（但 frontier 仍保留，用于绕行）
    for (const c of candidates) {
      if (c.margin < 0) continue
      result.push({ q: c.q, r: c.r })
      if (result.length >= maxSlots) break
    }
  }
  return result
}

// ─── 布局 ─────────────────────────────────────────────────────
const visibleNodes = computed<HcNode[]>(() => {
  if (!wsTreeMap.value.size) return []
  if (!navStack.value.length) return layoutRoots()
  return layoutCenter(navStack.value[navStack.value.length-1])
})

function layoutRoots(): HcNode[] {
  const wsList = props.workspaces ?? (props.rootPath ? [props.rootPath] : [])
  if (wsList.length === 1) {
    const ws = wsList[0]
    const root = wsTreeMap.value.get(ws)
    if (!root) return []
    return layoutCenter({ node:root, wsPath:ws })
  }
  // 多工作区：BFS 扩散分配槽位
  const slots = bfsSlots(wsList.length)
  return wsList.flatMap((ws, wi) => {
    const root = wsTreeMap.value.get(ws)
    if (!root) return []
    const s = slots[wi] ?? slots[0]
    const px = axialPx(s.q, s.r)
    return [mkNode(root, px.x, px.y, 1, false, true, wi, ws)]
  })
}

function layoutCenter(entry: StackEntry): HcNode[] {
  const { node: center, wsPath: ws } = entry
  const wi = wsIdx(ws)
  const nodes: HcNode[] = []

  const allChildren = [...(center.children ?? [])].sort((a, b) => (b.file_count ?? 0) - (a.file_count ?? 0))
  const total = allChildren.length
  if (total === 0) return nodes

  const pageCh = allChildren.slice(pageOffset.value, pageOffset.value + PAGE_SIZE)
  const needPaging = total > PAGE_SIZE

  if (needPaging) {
    // 分页模式：用 BFS 获取足够槽位，最后两个给翻页按钮
    const need = pageCh.length + 2
    const slots = bfsSlots(need)
    // 翻页按钮放在 BFS 最末两个槽（最远/最边缘，不占中心好位置）
    const prevS = slots[need - 2]
    const nextS = slots[need - 1]
    const prevPx = axialPx(prevS.q, prevS.r)
    const nextPx = axialPx(nextS.q, nextS.r)
    nodes.push(mkPageNode('prev', prevPx.x, prevPx.y, wi, ws, pageOffset.value > 0))
    nodes.push(mkPageNode('next', nextPx.x, nextPx.y, wi, ws, pageOffset.value + PAGE_SIZE < total))
    slots.slice(0, pageCh.length).forEach((s, i) => {
      const px = axialPx(s.q, s.r)
      nodes.push(mkNode(pageCh[i], px.x, px.y, 1, false, true, wi, ws))
    })
  } else {
    // 无分页：BFS 扩散填充子节点
    const slots = bfsSlots(pageCh.length)
    const occupied = new Set<string>(['0,0'])
    slots.forEach((s, i) => {
      occupied.add(axKey(s.q, s.r))
      const px = axialPx(s.q, s.r)
      nodes.push(mkNode(pageCh[i], px.x, px.y, 1, false, true, wi, ws))
    })

    // 孙节点：仅当子节点 ≤ 6 且总孙节点不多时展示
    if (pageCh.length <= 6) {
      const grandTotal = pageCh.reduce((s, c) => s + (c.children?.length ?? 0), 0)
      if (grandTotal > 0 && grandTotal <= 12) {
        // 从每个 ring-1 子节点出发，BFS 找其外侧未占用槽
        const ring1Nodes = nodes.filter(n => n.ring === 1)
        ring1Nodes.forEach(r1Node => {
          const grandChildren = (r1Node.children ?? [])
            .slice(0, Math.max(1, Math.floor(12 / ring1Nodes.length)))
          // 找 r1Node 轴坐标反推的邻格
          const candidates: {q:number,r:number,margin:number}[] = []
          for (const [dq, dr] of DIRS6) {
            // 从 r1Node 像素坐标推算邻格轴坐标（逆变换 axialPx）
            const nx = r1Node.cx + STEP*(dq + dr*0.5)
            const ny = r1Node.cy + STEP*(dr*Math.sqrt(3)/2)
            // 用像素坐标近似还原轴坐标（已知网格，直接算）
            const nr = Math.round(ny / (STEP * Math.sqrt(3) / 2))
            const nq = Math.round(nx / STEP - nr * 0.5)
            const k = axKey(nq, nr)
            if (!occupied.has(k)) {
              candidates.push({ q: nq, r: nr, margin: slotMargin(nq, nr) })
            }
          }
          candidates.sort((a, b) => b.margin - a.margin)
          grandChildren.forEach((gc, gi) => {
            const s = candidates[gi]
            if (!s) return
            occupied.add(axKey(s.q, s.r))
            const px = axialPx(s.q, s.r)
            nodes.push(mkGrandNode(gc, px.x, px.y, wi, ws, r1Node.path))
          })
        })
      }
    }
  }

  return nodes
}

function mkNode(folder:FolderNode, cx:number, cy:number, ring:number, isCenter:boolean, isChild:boolean, wsIndex:number, wsPath:string): HcNode {
  return {
    path:folder.path, name:folder.name, shortName:truncate(folder.name,7),
    file_count:folder.file_count,
    hasChildren:(folder.children?.length??0)>0,
    children:folder.children??[],
    cx, cy, ring, isCenter, isChild, wsIndex, wsPath,
    type: 'normal', r: R,
  }
}

function mkPageNode(dir: 'prev'|'next', cx:number, cy:number, wsIndex:number, wsPath:string, active: boolean): HcNode {
  return {
    path: `__page_${dir}__`,
    name: dir === 'prev' ? '◁' : '▷',
    shortName: dir === 'prev' ? '◁' : '▷',
    file_count: 0, hasChildren: false, children: [],
    cx, cy, ring: 1, isCenter: false, isChild: false,
    wsIndex, wsPath,
    type: dir,
    r: R * 0.7,
    parentPath: active ? 'active' : 'inactive',
  }
}

function mkGrandNode(folder:FolderNode, cx:number, cy:number, wsIndex:number, wsPath:string, parentPath:string): HcNode {
  return {
    path:folder.path, name:folder.name, shortName:truncate(folder.name,5),
    file_count:folder.file_count,
    hasChildren:(folder.children?.length??0)>0,
    children:folder.children??[],
    cx, cy, ring: 2, isCenter: false, isChild: true,
    wsIndex, wsPath,
    type: 'normal', r: Math.round(R * 0.72),
    parentPath,
  }
}

// ─── 名称滚动（悬停时循环往返滚动显示全称） ─────────────────────────
const scrollTimers = new WeakMap<HTMLElement, ReturnType<typeof setInterval>>()

function startScroll(e: MouseEvent) {
  const wrap = (e.currentTarget as Element).querySelector('.hc-label-wrap') as HTMLElement | null
  if (!wrap) return
  const span = wrap.querySelector('.hc-label-text') as HTMLElement | null
  if (!span) return

  const wrapW = wrap.offsetWidth || wrap.getBoundingClientRect().width
  const overflow = span.scrollWidth - wrapW
  if (overflow <= 2) return  // 未截断，无需滚动

  const duration = Math.max(1200, overflow * 25)  // ms
  const pauseMs  = 600

  // 重置到初始位置（保留 Y 轴居中）
  span.style.transition = 'none'
  span.style.transform = 'translateY(-50%) translateX(0)'

  let goingLeft = true
  const run = () => {
    span.style.transition = `transform ${duration}ms linear`
    span.style.transform = goingLeft
      ? `translateY(-50%) translateX(${-overflow}px)`
      : 'translateY(-50%) translateX(0)'
    goingLeft = !goingLeft
  }

  const t0 = setTimeout(() => {
    run()
    const interval = setInterval(run, duration + pauseMs)
    scrollTimers.set(wrap, interval)
  }, pauseMs)
  ;(wrap as any).__scrollT0 = t0
}

function stopScroll(e: MouseEvent) {
  const wrap = (e.currentTarget as Element).querySelector('.hc-label-wrap') as HTMLElement | null
  const span = wrap?.querySelector('.hc-label-text') as HTMLElement | null

  if (wrap) {
    clearTimeout((wrap as any).__scrollT0)
    const interval = scrollTimers.get(wrap)
    if (interval !== undefined) {
      clearInterval(interval)
      scrollTimers.delete(wrap)
    }
  }

  if (!span) return
  span.style.transition = 'transform 0.3s ease'
  span.style.transform = 'translateY(-50%) translateX(0)'
}

function wsIdx(ws:string) {
  const list = props.workspaces ?? []
  const i = list.indexOf(ws)
  return i>=0 ? i : 0
}

// ─── 连线 ─────────────────────────────────────────────────────
// ─── 样式辅助 ─────────────────────────────────────────────────
function hexFillStyle(node:HcNode): Record<string,string> {
  if (node.type === 'prev' || node.type === 'next') {
    return { opacity: node.parentPath === 'active' ? '1' : '0.4' }
  }
  return {}
}

// ─── 交互 ─────────────────────────────────────────────────────
const canGoBack = computed(() => navStack.value.length > 1)

function goBack() {
  if (!canGoBack.value) return
  navStack.value = navStack.value.slice(0, -1)
  const top = navStack.value[navStack.value.length - 1]
  selectedPath.value = top.node.path
  emit('select', top.node.path, top.wsPath)
}

function handleClick(node: HcNode) {
  // 翻页按钮
  if (node.type === 'prev') {
    if (pageOffset.value > 0) pageOffset.value = Math.max(0, pageOffset.value - PAGE_SIZE)
    return
  }
  if (node.type === 'next') {
    const center = navStack.value[navStack.value.length - 1]
    const total = center?.node.children?.length ?? 0
    if (pageOffset.value + PAGE_SIZE < total) pageOffset.value += PAGE_SIZE
    return
  }

  if (node.path === '__ws_root__') { navStack.value = []; return }

  // 全局多工作区模式：点击工作区根节点 → 切换工作区标签页
  const isMultiWs = (props.workspaces?.length ?? 0) > 1
  if (isMultiWs && navStack.value.length === 0 && props.workspaces?.includes(node.path)) {
    emit('switch-workspace', node.wsPath)
    return
  }

  // ring-2 孙节点
  if (node.ring === 2 && node.parentPath) {
    const parentFound = findNode(node.parentPath, node.wsPath)
    const selfFound   = findNode(node.path, node.wsPath)
    if (parentFound && selfFound) {
      const cur = navStack.value
      // 若 ring-1 父节点不在栈顶，先 push 父节点
      const stackTop = cur[cur.length-1]
      if (stackTop?.node.path !== node.parentPath) {
        navStack.value = [...cur, { node:parentFound, wsPath:node.wsPath }]
      }
      navStack.value = [...navStack.value, { node:selfFound, wsPath:node.wsPath }]
      pageOffset.value = 0
      selectedPath.value = node.path
      emit('select', node.path, node.wsPath)
    }
    return
  }

  // 点击 ring-1 子节点 → 进入
  const found = findNode(node.path, node.wsPath)
  if (!found) return
  navStack.value = [...navStack.value, { node:found, wsPath:node.wsPath }]
  pageOffset.value = 0
  selectedPath.value = node.path
  emit('select', node.path, node.wsPath)
}

function findNode(path:string, wsPath:string): FolderNode|null {
  const root = wsTreeMap.value.get(wsPath)
  if (!root) return null
  if (root.path===path) return root
  return searchKids(root.children, path)
}
function searchKids(nodes:FolderNode[]|undefined, path:string): FolderNode|null {
  if (!nodes) return null
  for (const n of nodes) {
    if (n.path===path) return n
    const f = searchKids(n.children, path)
    if (f) return f
  }
  return null
}

// 构建从工作区根到目标路径的节点链（含根与目标），用于恢复 navStack。
// 找不到完整链时返回 null。
function buildPathChain(root: FolderNode, targetPath: string): FolderNode[] | null {
  const norm = (p: string) => p.replace(/\\/g, '/')
  const target = norm(targetPath)
  if (norm(root.path) === target) return [root]

  const chain: FolderNode[] = []
  function dfs(node: FolderNode): boolean {
    chain.push(node)
    if (norm(node.path) === target) return true
    for (const child of node.children ?? []) {
      if (dfs(child)) return true
    }
    chain.pop()
    return false
  }
  return dfs(root) ? chain : null
}

/**
 * 把蜂巢导航同步到外部指定的目录，不触发 select。
 *
 * 只调整本组件的展开链与高亮：调用方（切换标签页/新建标签页）自己已经
 * 加载好文件列表，这里再 emit 会重复加载一次并可能与之竞争。
 *
 * @param targetPath 目标目录路径；空串表示不同步
 */
function syncToPath(targetPath: string) {
  if (!targetPath) return
  const norm = (p: string) => p.replace(/\\/g, '/')
  // 已经停在该目录，无需重建（点击节点后外部回写路径也会走到这里）
  if (norm(selectedPath.value) === norm(targetPath)) return

  // 找到拥有该路径的工作区子树；全局视图下有多棵树，取最长匹配前缀
  let ownerWs = ''
  for (const ws of wsTreeMap.value.keys()) {
    const w = norm(ws)
    const t = norm(targetPath)
    if (t === w || t.startsWith(w + '/')) {
      if (!ownerWs || w.length > norm(ownerWs).length) ownerWs = ws
    }
  }
  if (!ownerWs) return

  const root = wsTreeMap.value.get(ownerWs)
  if (!root) return

  const chain = buildPathChain(root, targetPath)
  if (!chain || chain.length === 0) return

  navStack.value = chain.map(node => ({ node, wsPath: ownerWs }))
  selectedPath.value = chain[chain.length - 1].path
}

// ─── 数据 ─────────────────────────────────────────────────────
async function loadWs(ws:string) {
  try {
    const res = await folderApi.getTree(ws)
    const root: FolderNode = {
      name:lastName(ws), path:ws,
      file_count:res.root_file_count, direct_file_count:res.root_file_count,
      children:res.folders, is_expanded:true,
    }
    wsTreeMap.value = new Map(wsTreeMap.value).set(ws, root)
  } catch(e){ console.error('HoneycombTree: failed to load', ws, e) }
}

async function loadAll() {
  const list = props.workspaces?.length ? props.workspaces : (props.rootPath?[props.rootPath]:[])
  if (!list.length) return
  loading.value = true
  navStack.value = []
  wsTreeMap.value = new Map()
  await Promise.all(list.map(ws=>loadWs(ws)))
  if (list.length===1) {
    const ws = list[0]
    const root = wsTreeMap.value.get(ws)
    if (root) {
      // 优先当前标签页已在的层级（切换工作区/重新挂载时它就是权威值），
      // 其次退回该标签页的层级记忆，都没有则停在根目录
      const remembered = props.currentPath || fileStore.getTabFolder(ws)
      const chain = remembered ? buildPathChain(root, remembered) : null
      if (chain && chain.length > 0) {
        navStack.value = chain.map(node => ({ node, wsPath: ws }))
        const leaf = chain[chain.length - 1]
        selectedPath.value = leaf.path
        emit('select', leaf.path, ws)
      } else {
        navStack.value = [{ node:root, wsPath:ws }]
        selectedPath.value = root.path
        emit('select', root.path, ws)
      }
    }
  }
  loading.value = false
}

// ─── 右键菜单 ─────────────────────────────────────────────────
const ctxVisible  = ref(false)
const ctxAnchorEl = ref<HTMLElement>()
const ctxNode     = ref<HcNode|null>(null)
const showDlg     = ref(false)
const newName     = ref('')
const creating    = ref(false)

const ctxEl = (() => {
  const el = document.createElement('div')
  el.style.cssText = 'position:fixed;left:-9999px;top:-9999px;width:1px;height:1px;pointer-events:none'
  document.body.appendChild(el)
  return el
})()

function handleCtx(node:HcNode, e:MouseEvent) {
  if (node.path==='__ws_root__') return
  ctxNode.value = node
  window.dispatchEvent(new Event('close-context-menus'))
  ctxEl.style.left=`${e.clientX}px`; ctxEl.style.top=`${e.clientY}px`
  ctxAnchorEl.value = ctxEl; ctxVisible.value = true
  lockExpanded()  // 右键菜单打开时锁定展开，防止鼠标移到 popover 上收起
}

// 图标右键：在当前根目录（navStack 底层）新建子目录
function handleIconCtx(e: MouseEvent) {
  const root = navStack.value[0]
  if (!root) return
  // 构造一个对应根目录的 HcNode 作为 ctxNode
  ctxNode.value = {
    path: root.node.path, name: root.node.name,
    shortName: truncate(root.node.name, 7),
    file_count: root.node.file_count, hasChildren: true,
    children: root.node.children ?? [],
    cx: 0, cy: 0, ring: 0, isCenter: true, isChild: false,
    wsIndex: wsIdx(root.wsPath), wsPath: root.wsPath,
    type: 'normal', r: R,
  }
  window.dispatchEvent(new Event('close-context-menus'))
  ctxEl.style.left=`${e.clientX}px`; ctxEl.style.top=`${e.clientY}px`
  ctxAnchorEl.value = ctxEl; ctxVisible.value = true
  lockExpanded()
}

function openCreateDlg() { ctxVisible.value=false; newName.value=''; showDlg.value=true }

// 触发文件夹移动/复制：交给父组件打开对话框
function emitFolderOp(mode: 'move' | 'copy') {
  ctxVisible.value = false
  unlockExpanded()
  const node = ctxNode.value
  if (!node) return
  emit('folder-op', { mode, path: node.path, wsPath: node.wsPath })
}

// ─── 拖拽放置：节点作为目标 ───────────────────────────────────
const dropActivePath = ref('')

function onNodeDragOver(node: HcNode, event: DragEvent) {
  // 翻页按钮不作为放置目标
  if (node.type === 'prev' || node.type === 'next') return
  const drag = getItemDrag()
  if (!hasItemDrag(event) && !drag) return
  if (drag?.kind === 'folder' && drag.folderPath === node.path) return
  event.preventDefault()
  dropActivePath.value = node.path
  // 拖拽悬停期间保持展开
  if (leaveTimer) { clearTimeout(leaveTimer); leaveTimer = null }
  isExpanded.value = true
  if (event.dataTransfer) {
    event.dataTransfer.dropEffect = itemDropEffect(event)
  }
}

function onNodeDragLeave(node: HcNode) {
  if (dropActivePath.value === node.path) dropActivePath.value = ''
}

function onNodeDrop(node: HcNode, event: DragEvent) {
  if (node.type === 'prev' || node.type === 'next') return
  if (!hasItemDrag(event) && !getItemDrag()) return
  event.preventDefault()
  event.stopPropagation()
  dropActivePath.value = ''
  emit('item-drop', { targetPath: node.path, targetWs: node.wsPath, copy: event.ctrlKey || event.metaKey })
}

// 当前右键节点是否是工作区根目录
const isCtxNodeRoot = computed(() => {
  const node = ctxNode.value
  if (!node) return false
  const wsList = props.workspaces ?? (props.rootPath ? [props.rootPath] : [])
  return wsList.includes(node.path)
})

function openDeleteDlg() {
  ctxVisible.value = false
  const node = ctxNode.value
  if (!node) return
  const isRoot = isCtxNodeRoot.value
  const label = isRoot ? `工作区「${node.name}」及其所有内容` : `目录「${node.name}」及其所有内容`
  // 范围落在这个目录里的媒体库：删除后这些范围会从库里去掉，事先说清楚
  const scoped = libraryStore.allLibraries.filter(library => library.roots.some(root => isPathWithin(root, node.path)))
  const note = scoped.length
    ? `媒体库${scoped.map(library => `「${library.name}」`).join('、')}的范围在其中，删除后会从库的范围里去掉，媒体库本身保留。`
    : ''
  ElMessageBox.confirm(
    `确定要删除${label}吗？此操作不可恢复。${note}`,
    isRoot ? '删除工作区' : '删除目录',
    { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning', confirmButtonClass: 'el-button--danger' }
  ).then(() => confirmDelete()).catch(() => { unlockExpanded() })
}

async function confirmDelete() {
  const node = ctxNode.value
  if (!node) return
  const ws = node.wsPath
  const isRoot = isCtxNodeRoot.value
  try {
    await folderApi.deleteFolder(ws, node.path)
    fileStore.removeFilesWithin(node.path)
    ElMessage.success(`已删除：${node.name}`)
    if (isRoot) {
      // 删除工作区：从 store 移除，重置本地状态
      appStore.removeWorkspace(ws)
      fileStore.forgetWorkspaceFolder(ws)
      wsTreeMap.value = new Map([...wsTreeMap.value].filter(([k]) => k !== ws))
      navStack.value = navStack.value.filter(e => e.wsPath !== ws)
      emit('workspace-removed', ws)
    } else {
      // 删除子目录：刷新工作区树，并修正 navStack（若被删目录在栈中则弹出）
      await loadWs(ws)
      navStack.value = navStack.value.filter(e => !e.node.path.startsWith(node.path))
      const cur = navStack.value[navStack.value.length - 1]
      if (cur) {
        const rf = findNode(cur.node.path, cur.wsPath)
        if (rf) navStack.value = [...navStack.value.slice(0, -1), { node: rf, wsPath: cur.wsPath }]
      }
    }
  } catch (err: any) {
    ElMessage.error(err?.response?.data?.detail || '删除失败')
  } finally {
    unlockExpanded()
  }
}

async function confirmCreate() {
  const name = newName.value.trim()
  const node = ctxNode.value
  if (!name||!node) return
  creating.value = true
  const ws = node.wsPath
  try {
    try {
      await folderApi.createFolder(ws, node.path, name)
    } catch(err:any) {
      if (err?.response?.status!==404) throw err
      await invoke('create_folder',{ path:`${node.path.replace(/[/\\]+$/,'')}/${name}` })
    }
    showDlg.value=false
    ElMessage.success(`已创建目录：${name}`)
    await loadWs(ws)
    const cur = navStack.value[navStack.value.length-1]
    if (cur) {
      const rf = findNode(cur.node.path, cur.wsPath)
      if (rf) navStack.value=[...navStack.value.slice(0,-1),{node:rf,wsPath:cur.wsPath}]
    }
  } catch(err:any) {
    ElMessage.error(err?.response?.data?.detail||'创建目录失败')
  } finally { creating.value=false }
}

// ─── 生命周期 ─────────────────────────────────────────────────
function closeCtx() { ctxVisible.value=false }

function initPosition() {
  const el = props.boundary
  if (!el) return
  const rect = el.getBoundingClientRect()
  if (rect.width === 0 && rect.height === 0) return
  posX.value = Math.min(rect.right, rect.left + ICON_W - 20)
  posY.value = Math.max(rect.top, rect.bottom - ICON_H - 20)
  posInitialized.value = true
}

onMounted(async ()=>{
  window.addEventListener('close-context-menus',closeCtx)
  // 等待下一帧再读取 boundary 的位置，确保 DOM 已渲染
  await nextTick()
  initPosition()
  // 订阅后端目录树变更事件，文件移动/复制/创建目录等操作后实时刷新
  unsubFolderChanged = wsClient.on<{ workspace: string }>('folder_tree_changed', async (data) => {
    const target = data?.workspace || ''
    const known = Array.from(wsTreeMap.value.keys())
    const targets = target ? known.filter(ws => ws === target) : known
    if (!targets.length) return
    await Promise.all(targets.map(ws => loadWs(ws)))
    // 修正 navStack：被刷新后的工作区树替换栈中节点引用，避免选中状态丢失
    if (navStack.value.length) {
      const cur = navStack.value[navStack.value.length - 1]
      if (targets.includes(cur.wsPath)) {
        const rf = findNode(cur.node.path, cur.wsPath)
        if (rf) navStack.value = [...navStack.value.slice(0, -1), { node: rf, wsPath: cur.wsPath }]
      }
    }
  })
})
onUnmounted(()=>{
  window.removeEventListener('close-context-menus',closeCtx)
  ctxEl.remove()
  if (leaveTimer) clearTimeout(leaveTimer)
  if (unsubFolderChanged) { unsubFolderChanged(); unsubFolderChanged = null }
})

watch(()=>[props.rootPath,...(props.workspaces??[])], ()=>loadAll(), { immediate:true })

// navStack 变化时重置分页（但翻页操作本身不触发，因为 navStack 不变）
watch(()=>navStack.value.length, () => { pageOffset.value = 0 })

// 外部目录变化（切换标签页、新建标签页、程序化跳转）时同步展开链。
// 不能靠 loadAll 兜住：它只在 workspaces/rootPath 变化时重跑，而切换标签页
// 两者都没变，蜂巢会一直停在上一个标签页的层级。
watch(() => props.currentPath, (p) => { if (p) syncToPath(p) })

// boundary 可能在 onMounted 之后才赋值（父组件 ref 在模板解析后才就绪），延迟补位
watch(()=>props.boundary, async (el)=>{ if (el && !posInitialized.value) { await nextTick(); initPosition() } })
</script>

<style scoped>
/* ─── 浮层根 ────────────────────────────────── */
.hc-float {
  position: fixed;
  top: 0; left: 0;
  z-index: 300;
  pointer-events: none;   /* 子元素按需开启 */
  display: flex;
  align-items: flex-start;
}

/* ─── 图标 ──────────────────────────────────── */
.hc-icon {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  pointer-events: all;
  cursor: grab;
  user-select: none;
  position: relative;
  z-index: 1;
  /* 无背景、无边框、无圆角——直接裸露六边形 */
  transition: transform 0.15s;
  filter: drop-shadow(0 3px 10px rgba(0,0,0,0.28));
}
.hc-float.expanded .hc-icon {
  transform: scale(1.06);
}
.hc-float.dragging .hc-icon {
  cursor: grabbing;
  transform: scale(1.1);
}
.hc-icon-svg { display: block; }
.hc-icon-glass {
  fill: color-mix(in srgb, var(--color-bg-primary) 70%, transparent);
}
.hc-icon-poly {
  fill: color-mix(in srgb, var(--color-accent-light) 45%, transparent);
  stroke: var(--color-accent);
  stroke-width: 2;
}
.hc-icon-txt {
  font-size: 16px;
  font-weight: 700;
  fill: var(--color-accent);
  pointer-events: none;
  paint-order: stroke fill;
  stroke: color-mix(in srgb, var(--color-bg-primary) 60%, transparent);
  stroke-width: 3;
  stroke-linejoin: round;
}
/* 返回上级徽章 */
.hc-back-badge {
  position: absolute;
  top: -8px;
  right: -8px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--color-accent);
  color: #fff;
  font-size: 11px;
  line-height: 18px;
  text-align: center;
  cursor: pointer;
  pointer-events: all;
  box-shadow: 0 2px 6px rgba(0,0,0,0.25);
  transition: transform 0.12s, background 0.12s;
  z-index: 2;
}
.hc-back-badge:hover {
  transform: scale(1.18);
  background: var(--color-accent-hover, var(--color-accent));
}

/* 脉冲波纹 */
.hc-ripple {
  fill: none;
  stroke: var(--color-accent);
  stroke-width: 1.2;
  opacity: 0;
  transform-origin: 0 0;
  animation: ripple 1.6s ease-out infinite;
}
.hc-ripple.r2 { animation-delay: 0.8s; }
@keyframes ripple {
  0%   { opacity: 0.5; transform: scale(1); }
  100% { opacity: 0;   transform: scale(1.8); }
}

/* ─── 蜂巢场景 SVG ──────────────────────────── */
.hc-scene {
  position: absolute;
  pointer-events: all;
  overflow: visible;
  /* left/top 由 sceneStyle 控制，让 SVG 原点 = 图标中心 */
  transition: left 0.22s cubic-bezier(0.25, 0.46, 0.45, 0.94),
              top  0.22s cubic-bezier(0.25, 0.46, 0.45, 0.94);
}

/* ─── 连线（细实线，无虚线） ─────────────────── */
.hc-edge {
  stroke: color-mix(in srgb, var(--color-accent) 25%, var(--color-border));
  stroke-width: 1;
  opacity: 0.5;
  animation: edgeFadeIn 0.3s ease both;
}
.hc-edge.ring2 {
  stroke: color-mix(in srgb, var(--color-border) 60%, transparent);
  stroke-width: 0.7;
  opacity: 0.35;
}
@keyframes edgeFadeIn {
  from { opacity: 0; }
  to   { opacity: 1; }
}

/* ─── 节点 ──────────────────────────────────── */
.hc-node-g {
  cursor: pointer;
  animation: nodeSpawn 0.32s cubic-bezier(0.34,1.56,0.64,1) both;
}

/* ring-2 孙节点 */
.hc-node-g.is-ring2 {
  opacity: 0.88;
}
.hc-node-g.is-ring2:hover { opacity: 1; }

/* 翻页按钮 */
.hc-node-g.is-page-btn { cursor: pointer; }
.hc-node-g.is-page-inactive { cursor: default; pointer-events: none; }

@keyframes nodeSpawn {
  from { opacity: 0; transform: scale(0.4); }
  to   { opacity: 1; transform: scale(1); }
}

/* 毛玻璃底层：模糊背景色，形成磨砂质感 */
.hc-hex-glass {
  fill: color-mix(in srgb, var(--color-bg-primary) 72%, transparent);
  transition: fill 0.15s;
}
.hc-node-g:hover .hc-hex-glass {
  fill: color-mix(in srgb, var(--color-bg-primary) 85%, transparent);
}
.hc-hex-glass.glass-selected {
  fill: color-mix(in srgb, var(--color-accent-light) 55%, var(--color-bg-primary));
}
/* 翻页按钮毛玻璃底层：active 时强调色调 */
.hc-node-g.is-page-btn .hc-hex-glass {
  fill: color-mix(in srgb, var(--color-accent-light) 30%, var(--color-bg-primary));
}
.hc-node-g.is-page-btn:hover .hc-hex-glass {
  fill: color-mix(in srgb, var(--color-accent-light) 50%, var(--color-bg-primary));
}

/* 半透明色彩层（叠在毛玻璃上） */
.hc-hex-fill {
  fill: color-mix(in srgb, var(--color-bg-secondary) 45%, transparent);
  transition: fill 0.15s;
}
.hc-node-g:hover .hc-hex-fill {
  fill: color-mix(in srgb, var(--color-bg-hover) 55%, transparent);
}
.hc-hex-fill.fill-selected {
  fill: color-mix(in srgb, var(--color-accent-light) 40%, transparent);
}

.hc-hex-stroke {
  fill: none;
  stroke: color-mix(in srgb, var(--color-border) 80%, transparent);
  stroke-width: 1.5;
  transition: stroke 0.18s, stroke-width 0.18s;
}
.hc-node-g:hover .hc-hex-stroke {
  stroke: color-mix(in srgb, var(--color-accent) 50%, var(--color-border));
  stroke-width: 2;
}
.hc-hex-stroke.stroke-selected {
  stroke: var(--color-accent);
  stroke-width: 2.5;
}
/* 拖拽放置高亮 */
.hc-node-g.is-drop-active .hc-hex-stroke {
  stroke: var(--color-accent);
  stroke-width: 3;
  stroke-dasharray: 5 3;
}

/* 毛玻璃整体投影 */
.hc-scene { filter: drop-shadow(0 6px 20px rgba(0,0,0,0.28)); }

/* ─── 文字（foreignObject 内 HTML） ─────────── */
.hc-label-wrap {
  width: 100%;
  height: 100%;
  position: relative;
  overflow: hidden;
  pointer-events: all;
  cursor: pointer;
}
.hc-label-text {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  width: 100%;
  display: block;
  text-align: center;
  text-shadow: 0 0 6px var(--color-bg-primary), 0 0 6px var(--color-bg-primary);
  pointer-events: none;
  /* 绝对定位撑满 wrap，居中文字 */
  position: absolute;
  left: 0;
  top: 50%;
  transform: translateY(-50%);
}
.hc-label-sm .hc-label-text {
  font-size: 10px;
  font-weight: 500;
}
/* 悬停时允许文字溢出 wrap（由 JS translateX 驱动，wrap overflow:hidden 负责裁剪） */
.hc-node-g:hover .hc-label-text {
  text-overflow: clip;
  overflow: visible;
}

.hc-cnt {
  font-size: 11px;
  fill: var(--color-text-secondary);
  pointer-events: none;
  font-weight: 400;
}
.hc-dot {
  fill: var(--color-accent);
  opacity: 0.8;
}
.hc-page-arrow {
  font-size: 18px;
  fill: var(--color-accent);
  pointer-events: none;
  font-weight: 700;
}

/* ─── 加载 ──────────────────────────────────── */
.hc-loading-hint {
  position: absolute;
  top: 56px; left: 50%;
  transform: translateX(-50%);
  color: var(--color-text-secondary);
  pointer-events: none;
}
.hc-spin { animation: spin 1s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }

/* ─── 右键菜单 ──────────────────────────────── */
.context-menu { padding: 4px 0; }
.context-menu-item {
  display: flex; align-items: center; gap: 8px;
  padding: 8px 12px; cursor: pointer; font-size: 13px;
  border-radius: 6px; transition: background 0.12s;
}
.context-menu-item:hover { background: var(--color-bg-secondary); }
.context-menu-item--danger { color: var(--el-color-danger); }
.context-menu-item--danger:hover { background: color-mix(in srgb, var(--el-color-danger) 10%, transparent); }
.create-hint { font-size: 13px; color: var(--color-text-secondary); }
</style>
