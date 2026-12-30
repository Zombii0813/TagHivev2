// 使用现有 Vite SSR 执行真实 Pinia actions，网络接口以可控延迟替换。
import assert from 'node:assert/strict'
import { createServer } from 'vite'
import { createPinia, getActivePinia, setActivePinia } from 'pinia'
import { createSSRApp, effectScope, ssrContextKey, nextTick, reactive } from 'vue'
import { renderToString } from 'vue/server-renderer'
import ElementPlus, { ElMessage, ElMessageBox, ID_INJECTION_KEY, ZINDEX_INJECTION_KEY } from 'element-plus'

const storage = new Map()
globalThis.localStorage = {
  getItem: key => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, String(value)),
  removeItem: key => storage.delete(key),
}
const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' })
const results = []
try {
  const {
    useFileStore, GRID_SIZE_DEFAULT, GRID_SIZE_MAX, GRID_SIZE_MIN, GRID_SIZE_PRESETS, GRID_SIZE_STEP,
  } = await server.ssrLoadModule('/src/stores/files.ts')
  const { useAppStore } = await server.ssrLoadModule('/src/stores/app.ts')
  const { useTagStore } = await server.ssrLoadModule('/src/stores/tags.ts')
  const { fileApi } = await server.ssrLoadModule('/src/api/files.ts')
  const { folderApi } = await server.ssrLoadModule('/src/api/folders.ts')
  const { tagApi } = await server.ssrLoadModule('/src/api/tags.ts')
  const {
    toPersisted, fromPersisted, createTab, TABS_KEY, loadPersistedTabs, isTabAt, MAX_TABS,
  } = await server.ssrLoadModule('/src/stores/browserTabs.ts')
  const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r }); return { promise, resolve } }
  const response = name => ({ files: [{ id: name === 'new' ? 2 : 1, name, tag_ids: [] }], total: 1, has_more: false })
  const test = async (name, run) => { storage.clear(); setActivePinia(createPinia()); await run(); results.push({ name, passed: true }); console.log(`PASS ${name}`) }
  tagApi.getAll = async () => []

  await test('F08: delayed old search cannot replace new search', async () => {
    const store = useFileStore(), app = useAppStore()
    app.workspaces = ['A']; store.activeTab.workspace = 'A'
    const old = deferred(), current = deferred()
    fileApi.search = query => query.text === 'old' ? old.promise : current.promise
    store.activeTab.searchText = 'old'; const one = store.search()
    store.activeTab.searchText = 'new'; const two = store.search()
    current.resolve(response('new')); await two
    old.resolve(response('old')); await one
    assert.equal(store.files[0].name, 'new')
    assert.equal(store.isLoading, false)
  })
  await test('F08: delayed folder response cannot replace newer folder', async () => {
    const store = useFileStore(); store.activeTab.browseMode = 'explorer'
    const old = deferred(), current = deferred()
    folderApi.getContents = path => path === 'A' ? old.promise : current.promise
    const one = store.loadFolderContents('A'), two = store.loadFolderContents('B')
    current.resolve({ ...response('new'), dirs: [] }); await two
    old.resolve({ ...response('old'), dirs: [] }); await one
    assert.equal(store.currentFolderPath, 'B'); assert.equal(store.files[0].name, 'new')
  })
  await test('F08: stale pagination cannot append to replaced query', async () => {
    const store = useFileStore(), page = deferred()
    store.activeTab.searchText = 'old'; store.activeTab.hasMore = true
    fileApi.search = query => query.offset ? page.promise : Promise.resolve(response('new'))
    store.activeTab.files = response('old').files
    const loading = store.loadMore()
    store.activeTab.searchText = 'new'; await store.search()
    page.resolve(response('old')); await loading
    assert.deepEqual(store.files.map(file => file.name), ['new'])
  })
  await test('F09/F18: filters compose per tab and use registered roots', async () => {
    const store = useFileStore(), app = useAppStore(); app.workspaces = ['A', 'B']; app.activeWorkspace = 'B'
    const tab = store.activeTab; tab.workspace = 'A'; tab.browseMode = 'all'
    tab.searchText = 'photo'; tab.searchType = 'image'
    let captured
    fileApi.search = async query => { captured = query; return response('new') }
    await store.filterByTags([7])
    assert.equal(captured.root, 'A'); assert.equal(captured.text, 'photo')
    assert.deepEqual(captured.types, ['image']); assert.deepEqual(captured.tags, [7])
    tab.browseMode = 'explorer'; tab.currentFolderPath = 'A/sub'; await store.reloadCurrentView()
    assert.equal(captured.root, 'A/sub'); assert.deepEqual(captured.tags, [7])
    tab.isGlobalView = true; tab.browseMode = 'all'; await store.search()
    assert.deepEqual(captured.roots, ['A', 'B'])
    app.workspaces = ['A']; await store.search(); assert.deepEqual(captured.roots, ['A'])
    app.workspaces = []; await store.search(); assert.deepEqual(captured.roots, [])
  })
  await test('F09: text, type and tags survive tab persistence', async () => {
    const tab = useFileStore().activeTab
    tab.searchText = 'photo'; tab.searchType = 'image'; tab.searchQuery = { tags: [4, 8] }
    const restored = fromPersisted(toPersisted(tab))
    assert.equal(restored.searchText, 'photo'); assert.equal(restored.searchType, 'image')
    assert.deepEqual(restored.searchQuery.tags, [4, 8])
  })
  await test('UI-04: pinned flag survives persistence, old data restores unpinned', async () => {
    const tab = useFileStore().activeTab
    assert.equal(tab.pinned, false)
    assert.equal(fromPersisted(toPersisted(tab)).pinned, false)
    tab.pinned = true
    assert.equal(toPersisted(tab).pinned, true)
    assert.equal(fromPersisted(toPersisted(tab)).pinned, true)

    // 旧版本落盘的数据没有这个字段；不是布尔真的值一律当作没固定
    storage.set(TABS_KEY, JSON.stringify({
      tabs: [
        { id: 't1', workspace: 'A', browseMode: 'all' },
        { id: 't2', workspace: 'A', browseMode: 'all', pinned: 'yes' },
        { id: 't3', workspace: 'A', browseMode: 'all', pinned: true },
      ],
      activeId: 't3',
    }))
    assert.deepEqual(loadPersistedTabs().tabs.map(item => item.pinned), [false, false, true])

    // 重启后固定状态还在；之后再改也会落盘
    setActivePinia(createPinia())
    const store = useFileStore()
    assert.equal(store.activeTab.id, 't3'); assert.equal(store.activeTab.pinned, true)
    assert.deepEqual(store.tabList.map(item => item.pinned), [false, false, true])
    store.setTabPinned('t1', true); await nextTick()
    assert.deepEqual(JSON.parse(storage.get(TABS_KEY)).tabs.map(item => item.pinned), [true, false, true])
    // 标签页已经不在了：不报错
    store.setTabPinned('closed-tab', true)
  })
  await test('UI-04: a custom tab name stays on its own tab, survives persistence and goes with its place', async () => {
    const { tabTitle, placeTitle } = await server.ssrLoadModule('/src/stores/browserTabs.ts')
    storage.set(TABS_KEY, JSON.stringify({
      // 旧版本落盘的数据没有这个字段；不是字符串的一律当作没起过名字
      tabs: [
        { id: 't1', workspace: 'A', browseMode: 'folder', currentFolderPath: 'A/x' },
        { id: 't2', workspace: 'A', browseMode: 'folder', currentFolderPath: 'A/x', customTitle: 3 },
        { id: 't3', workspace: 'B', browseMode: 'all', customTitle: '待整理' },
      ],
      activeId: 't1',
    }))
    assert.deepEqual(loadPersistedTabs().tabs.map(item => item.customTitle), ['', '', '待整理'])
    setActivePinia(createPinia())
    const store = useFileStore(), app = useAppStore()
    const titles = () => store.tabList.map(tab => tabTitle(tab))
    assert.deepEqual(titles(), ['A：x', 'A：x', '待整理'])

    // 同一位置的另一个标签页不受影响；首尾空白去掉
    store.renameTab('t1', ' 照片 '); await nextTick()
    assert.deepEqual(titles(), ['照片', 'A：x', '待整理'])
    assert.deepEqual(JSON.parse(storage.get(TABS_KEY)).tabs.map(item => item.customTitle), ['照片', '', '待整理'])
    // 换了目录名字也不变，按位置算的标题仍取得到；留空恢复按位置显示
    const first = store.tabs.get('t1')
    first.currentFolderPath = 'A/y'
    assert.equal(tabTitle(first), '照片'); assert.equal(placeTitle(first), 'A：y')
    store.renameTab('t1', '  ')
    assert.equal(tabTitle(first), 'A：y')
    // 标签页已经不在了：不报错
    store.renameTab('closed-tab', 'x')

    // 所在的工作区被移除、标签页原地重置到别处：名字是冲着原来那里起的，一并清掉
    await store.closeTab('t2'); await store.closeTab('t3')
    store.renameTab('t1', '照片')
    app.workspaces = ['C']; app.activeWorkspace = 'C'
    await store.closeWorkspaceTabs('A')
    assert.equal(first.workspace, 'C'); assert.equal(first.customTitle, '')
    store.renameTab('t1', '照片'); first.workspace = 'gone'
    store.followAppWorkspace('C', false)
    assert.equal(first.workspace, 'C'); assert.equal(first.customTitle, '')
    // 工作区还在、只是换到另一个：名字留着
    app.workspaces = ['C', 'D']
    store.renameTab('t1', '照片'); store.followAppWorkspace('D', false)
    assert.equal(first.workspace, 'D'); assert.equal(first.customTitle, '照片')
  })
  await test('UI-04: moveTab reorders the tabs, keeps the active one and persists the order', async () => {
    const tab = id => ({ id, workspace: 'A', browseMode: 'all' })
    storage.set(TABS_KEY, JSON.stringify({ tabs: [tab('a'), tab('b'), tab('c'), tab('d')], activeId: 'b' }))
    setActivePinia(createPinia())
    const store = useFileStore()
    const order = () => store.tabList.map(item => item.id).join('')
    store.moveTab('a', 2); assert.equal(order(), 'bcad')
    store.moveTab('d', 0); assert.equal(order(), 'dbca')
    store.moveTab('b', 3); assert.equal(order(), 'dcab')
    assert.equal(store.activeTabId, 'b')
    await nextTick()
    assert.deepEqual(JSON.parse(storage.get(TABS_KEY)).tabs.map(item => item.id), ['d', 'c', 'a', 'b'])
    // 原地不动、标签页已经不在了：顺序不变
    store.moveTab('c', 1); store.moveTab('closed-tab', 0)
    assert.equal(order(), 'dcab')
  })
  await test('UI-08-15: the lasso picks files by grid geometry, whether or not their rows are rendered', async () => {
    const { lassoIndexes } = await server.ssrLoadModule('/src/utils/lassoHit.ts')
    // 3 列，卡片 100×110（行高 120、上下各留 5），列距 10；第一行左上角在 (20, 40)
    const grid = { left: 20, top: 40, rowHeight: 120, inset: 5, cellWidth: 100, gap: 10, columns: 3 }
    const pick = (left, top, right, bottom, count = 8, over = {}) =>
      lassoIndexes({ left, top, right, bottom }, { ...grid, ...over }, count)
    // 碰到一角就算；末行不满时没有多余的
    assert.deepEqual(pick(110, 100, 135, 170), [0, 1, 3, 4])
    assert.deepEqual(pick(0, 0, 500, 1000), [0, 1, 2, 3, 4, 5, 6, 7])
    // 只在行、列之间的空隙里，或刚好贴着边：不算
    assert.deepEqual(pick(120, 50, 130, 100), [])
    assert.deepEqual(pick(30, 155, 90, 165), [])
    assert.deepEqual(pick(0, 50, 20, 100), []); assert.deepEqual(pick(30, 0, 90, 45), [])
    assert.deepEqual(pick(30, 154.5, 90, 165), [0]); assert.deepEqual(pick(30, 155, 90, 165.5), [3])
    // 滚动之后第一行在视口上方很远：滚出去的行照样算在框里
    assert.deepEqual(pick(30, -9000, 90, 60, 300, { top: -8960 }).length, 76)
    // 没有文件、还没量到尺寸
    assert.deepEqual(pick(0, 0, 500, 500, 0), []); assert.deepEqual(pick(0, 0, 500, 500, 8, { columns: 0 }), [])
  })
  await test('UI-04: isTabAt tells libraries, workspaces and the global view apart', async () => {
    const library = { libraryId: 3, facetId: null, valueId: null, conds: [], unsorted: false }
    const inLibrary = createTab({ workspace: 'A', browseMode: 'library', library })
    const inWorkspace = createTab({ workspace: 'A', browseMode: 'tree' })
    const inGlobal = createTab({ workspace: 'A', isGlobalView: true })
    const libraryFromGlobal = createTab({ workspace: '', isGlobalView: true, browseMode: 'library', library })
    const A = { workspace: 'A', isGlobalView: false }, B = { workspace: 'B', isGlobalView: false }
    const GLOBAL = { workspace: '', isGlobalView: true }
    // 媒体库页只认同一个库；它记着的工作区、全局视图只是「离开后回哪」，不算在那里
    assert.equal(isTabAt(inLibrary, { libraryId: 3 }), true)
    assert.equal(isTabAt(inLibrary, { libraryId: 4 }), false)
    assert.equal(isTabAt(inLibrary, A), false); assert.equal(isTabAt(inLibrary, GLOBAL), false)
    assert.equal(isTabAt(libraryFromGlobal, GLOBAL), false)
    // 工作区页不在任何库里（哪怕 library 字段里留着上次的位置）
    inWorkspace.library = library
    assert.equal(isTabAt(inWorkspace, { libraryId: 3 }), false)
    assert.equal(isTabAt(inWorkspace, A), true); assert.equal(isTabAt(inWorkspace, B), false)
    assert.equal(isTabAt(inWorkspace, GLOBAL), false)
    // 全局视图页与工作区页互不相认：全局视图页记着的工作区不算
    assert.equal(isTabAt(inGlobal, GLOBAL), true)
    assert.equal(isTabAt(inGlobal, A), false)
  })
  await test('UI-04: a pinned tab cannot be closed until unpinned, but goes with its workspace', async () => {
    const store = useFileStore(), app = useAppStore()
    app.workspaces = ['A', 'B']; app.activeWorkspace = 'A'
    fileApi.search = async () => response('new')
    const first = store.activeTab
    first.workspace = 'A'; first.currentFolderPath = 'A'
    const add = init => { const tab = createTab(init); store.tabs.set(tab.id, tab); store.tabOrder.push(tab.id); return store.tabs.get(tab.id) }
    const second = add({ workspace: 'B', currentFolderPath: 'B' })

    // 固定的关不掉（后台的、当前的都一样）；取消固定后才能关
    store.setTabPinned(second.id, true)
    await store.closeTab(second.id)
    assert.equal(store.tabList.length, 2)
    store.setTabPinned(first.id, true)
    await store.closeTab(first.id)
    assert.equal(store.tabList.length, 2); assert.equal(store.activeTabId, first.id)
    store.setTabPinned(first.id, false)
    store.setTabPinned(second.id, false)
    await store.closeTab(second.id)
    assert.deepEqual(store.tabList.map(tab => tab.id), [first.id])

    // 工作区被移除：它的固定页照关
    const pinnedB = add({ workspace: 'B', currentFolderPath: 'B', pinned: true })
    app.workspaces = ['A']
    await store.closeWorkspaceTabs('B')
    assert.equal(store.tabs.has(pinnedB.id), false); assert.equal(store.tabList.length, 1)
    // 只剩一页、它的工作区也被移除了：原地重置到活动工作区，固定一并取消
    first.pinned = true
    app.workspaces = ['C']; app.activeWorkspace = 'C'
    await store.closeWorkspaceTabs('A')
    assert.equal(store.tabList.length, 1)
    assert.equal(first.workspace, 'C'); assert.equal(first.pinned, false)

    // 启动时剔除失效的标签页：同样的规则
    const gone = add({ workspace: 'gone', currentFolderPath: 'gone', pinned: true })
    await store.pruneInvalidTabs(['C'])
    assert.equal(store.tabs.has(gone.id), false); assert.equal(store.tabList.length, 1)
    first.workspace = 'gone'; first.pinned = true
    await store.pruneInvalidTabs(['C'])
    assert.equal(first.workspace, 'C'); assert.equal(first.pinned, false)
    // 工作区还在的固定页不受影响
    first.pinned = true
    await store.pruneInvalidTabs(['C']); await store.closeWorkspaceTabs('B')
    assert.equal(first.pinned, true); assert.equal(first.workspace, 'C')
  })
  await test('F06: preexisting cyclic tags cannot loop descendant traversal', async () => {
    const tags = useTagStore(); tags.tags = [{ id: 1, parent_id: 2 }, { id: 2, parent_id: 1 }]
    assert.deepEqual(tags.getDescendantIds(1), [2])
  })
  await test('R01: changing the place clears the selection, changing the filter keeps it', async () => {
    const store = useFileStore(); store.activeTab.workspace = 'A'
    fileApi.search = async () => response('old')
    await store.search(); store.selectFile(1)
    await store.search(); assert.equal(store.selectedIds.has(1), true)
    const pending = deferred(); fileApi.search = () => pending.promise
    store.activeTab.searchText = 'changed'; const changing = store.search()
    // 新结果还没到：不接受新的选择，原有的留着
    store.selectFile(2); store.selectAll(); assert.deepEqual([...store.selectedIds], [1])
    pending.resolve(response('new')); await changing
    assert.deepEqual([...store.selectedIds], [1]); assert.equal(store.activeId, 1)
    assert.equal(store.activeFile.name, 'old'); assert.equal(store.hiddenSelectedCount, 1)
    // 换工作区：清掉
    store.activeTab.workspace = 'B'; await store.search()
    assert.equal(store.selectedCount, 0); assert.equal(store.activeId, null)
  })
  /** 让 fileApi.search 按搜索词、类型、标签从一份可变的文件表里作答 */
  const serveRows = rows => {
    fileApi.search = async query => {
      const files = rows.filter(row => (!query.text || row.name.includes(query.text))
        && (!query.types || query.types.includes(row.type))
        && (!query.tags?.length || query.tags.some(id => row.tag_ids.includes(id))))
        .map(row => ({ ...row, tag_ids: [...row.tag_ids] }))
      return { files, total: files.length, has_more: false }
    }
  }
  const row = (id, name, type = 'image', tag_ids = []) => ({ id, name, path: `A/${name}`, type, size: 1, tag_ids })
  await test('UI-07: a selection survives search, type and tag filters, and gathers across them', async () => {
    const store = useFileStore(), app = useAppStore(); app.workspaces = ['A']; app.activeWorkspace = 'A'
    const tab = store.activeTab; tab.workspace = 'A'; tab.browseMode = 'all'
    const rows = [row(1, 'cat.jpg', 'image', [7]), row(2, 'dog.jpg'), row(3, 'cat.mp4', 'video')]
    serveRows(rows)
    tab.searchText = 'cat'; await store.search()
    store.selectFile(1)
    // 换搜索词：选中的不在结果里，记录留着；再选一个就攒到一起
    tab.searchText = 'dog'; await store.search()
    assert.deepEqual(store.files.map(file => file.id), [2])
    assert.deepEqual(store.selectedFiles.map(file => file.name), ['cat.jpg']); assert.equal(store.hiddenSelectedCount, 1)
    store.selectFile(2, true)
    // 同一条件下刷新也不会把被挡住的当成删掉了
    await store.search(); assert.deepEqual([...store.selectedIds], [1, 2])
    tab.searchType = 'video'; tab.searchText = ''; await store.search()
    assert.deepEqual([...store.selectedIds], [1, 2]); assert.equal(store.hiddenSelectedCount, 2)
    tab.searchType = ''; await store.filterByTags([7]); assert.deepEqual([...store.selectedIds], [1, 2])
    // 取消全部筛选：都还在，也都列出来了
    await store.filterByTags([]); assert.deepEqual([...store.selectedIds], [1, 2])
    assert.equal(store.hiddenSelectedCount, 0); assert.equal(store.activeId, 2)

    // 被挡住期间在应用外删掉：没有筛选、全部列出时才认定不见了
    tab.searchText = 'dog'; await store.search()
    rows.splice(0, 1); tab.searchText = ''; await store.search()
    assert.deepEqual([...store.selectedIds], [2])
    // 列着的选中项在同一条件下刷新后没了：去掉
    rows.splice(0, 1); await store.search()
    assert.equal(store.selectedCount, 0); assert.equal(store.activeId, null)
  })
  await test('UI-07: retrying a failed filter does not drop the files it hides', async () => {
    const store = useFileStore(); const tab = store.activeTab; tab.workspace = 'A'; tab.browseMode = 'all'
    const rows = [row(1, 'cat.jpg'), row(2, 'dog.jpg')]
    serveRows(rows); await store.search(); store.selectFile(1)
    const serve = fileApi.search
    fileApi.search = async () => { throw new Error('offline') }
    tab.searchText = 'dog'; await store.search(); assert.match(tab.queryError, /搜索失败/)
    fileApi.search = serve; await store.search()
    assert.deepEqual(store.files.map(file => file.id), [2]); assert.deepEqual([...store.selectedIds], [1])
  })
  await test('UI-07: clearing a search in a folder keeps files picked from its subfolders; other folders and modes clear', async () => {
    const store = useFileStore(), app = useAppStore(); app.workspaces = ['A']; app.activeWorkspace = 'A'
    const tab = store.activeTab; tab.workspace = 'A'; tab.browseMode = 'explorer'
    serveRows([row(1, 'cat.jpg'), row(2, 'dog.jpg')])
    // 目录列表只有当前这一层：1 在子目录里
    folderApi.getContents = async () => ({ files: [row(2, 'dog.jpg')], dirs: [], total: 1, has_more: false })
    await store.loadFolderContents('A/x')
    store.selectFile(2)
    tab.searchText = 'cat'; await store.reloadCurrentView()
    store.selectFile(1, true)
    tab.searchText = ''; await store.reloadCurrentView()
    assert.deepEqual([...store.selectedIds], [2, 1]); assert.equal(store.hiddenSelectedCount, 1)
    await store.reloadCurrentView(); assert.deepEqual([...store.selectedIds], [2, 1])
    await store.loadFolderContents('A/y'); assert.equal(store.selectedCount, 0)
    // 没动筛选、只换浏览模式：照旧清掉
    await store.loadFolderContents('A'); store.selectFile(2)
    tab.browseMode = 'all'; await store.search({ root: 'A' }); assert.equal(store.selectedCount, 0)
  })
  await test('UI-07: a selected file gone from a long list is dropped once every page is loaded', async () => {
    const store = useFileStore(), app = useAppStore(); app.workspaces = ['A']; app.activeWorkspace = 'A'
    const tab = store.activeTab; tab.workspace = 'A'; tab.browseMode = 'all'
    const rows = Array.from({ length: 1200 }, (_, index) => row(index + 1, `${index + 1}.jpg`))
    const page = query => {
      const list = rows.filter(item => !query.text || item.name.includes(query.text)), offset = query.offset ?? 0
      const files = list.slice(offset, offset + (query.limit ?? 500)).map(item => ({ ...item }))
      return { files, total: list.length, has_more: offset + files.length < list.length }
    }
    fileApi.search = async query => page(query)
    // 带着搜索词：列出的不是整个范围，只能靠「刷新前列着」认定
    tab.searchText = '.jpg'; await store.search(); store.selectFile(3); store.selectFile(4, true)
    rows.splice(2, 1)
    await store.search(); assert.deepEqual([...store.selectedIds], [3, 4])
    // 再刷新一次，待核对的还记着
    await store.search(); await store.loadMore(); assert.deepEqual([...store.selectedIds], [3, 4])
    await store.loadMore(); assert.equal(tab.hasMore, false); assert.deepEqual([...store.selectedIds], [4])

    // 目录列表同样；中途换了条件就不再追究
    tab.browseMode = 'tree'; tab.searchText = ''
    folderApi.getContents = async (path, offset, limit) => page({ offset, limit })
    await store.loadFolderContents('A'); store.selectFile(4); store.selectFile(5, true)
    rows.splice(rows.findIndex(item => item.id === 4), 1)
    await store.loadFolderContents('A'); assert.equal(store.selectedCount, 2)
    await store.loadMoreFolderContents(); await store.loadMoreFolderContents()
    assert.equal(tab.hasMore, false); assert.deepEqual([...store.selectedIds], [5])
  })
  await test('UI-07: hidden selections follow folder moves, folder deletions and merged tags', async () => {
    const store = useFileStore(), app = useAppStore(); app.workspaces = ['A']; app.activeWorkspace = 'A'
    const tab = store.activeTab; tab.workspace = 'A'; tab.browseMode = 'all'
    const rows = [row(1, 'x/cat.jpg', 'image', [7, 8]), row(2, 'x2/cat.jpg', 'image', [7]), row(3, 'dog.jpg')]
    serveRows(rows); await store.search(); store.selectAll()
    tab.searchText = 'dog'; await store.search(); assert.equal(store.hiddenSelectedCount, 2)
    // 跨工作区移动后接口报回的标签一并回填
    store.updateFileRecords([{ ...rows[0], path: 'A/y/x/cat.jpg', tag_ids: [7] }])
    assert.equal(store.selectedFiles[0].path, 'A/y/x/cat.jpg'); assert.deepEqual(store.selectedFiles[0].tag_ids, [7])
    store.remapMergedTags([[7, 9]]); assert.deepEqual(store.selectedFiles.map(file => file.tag_ids), [[9], [9], []])
    // 名字只是前缀相同的目录不受影响
    store.removeFilesWithin('A/x'); assert.equal(store.selectedCount, 3)
    store.removeFilesWithin('A\\y'); assert.deepEqual([...store.selectedIds], [2, 3]); assert.equal(tab.totalCount, 1)
  })
  await test('UI-07: hidden selections follow renames and deletions without upsetting the total', async () => {
    const store = useFileStore(); const tab = store.activeTab; tab.workspace = 'A'; tab.browseMode = 'all'
    serveRows([row(1, 'cat.jpg'), row(2, 'dog.jpg')])
    await store.search(); store.selectFile(1)
    tab.searchText = 'dog'; await store.search()
    store.updateFileRecords([row(1, 'kitten.jpg')])
    assert.equal(store.activeFile.name, 'kitten.jpg'); assert.equal(store.activeFile.path, 'A/kitten.jpg')
    store.addTagsToFiles([1, 2], [5]); assert.deepEqual(store.activeFile.tag_ids, [5]); assert.deepEqual(store.files[0].tag_ids, [5])
    assert.equal(store.totalCount, 1)
    store.removeFile(1); assert.equal(store.selectedCount, 0); assert.equal(store.totalCount, 1)
    store.removeFile(2); assert.equal(store.totalCount, 0)
  })
  await test('R07: rejected query keeps last results and exposes retry state', async () => {
    const store = useFileStore(); fileApi.search = async () => response('old')
    await store.search(); const applied = store.activeTab.appliedQuery
    fileApi.search = async () => { throw new Error('offline') }
    store.activeTab.searchText = 'changed'; await store.search()
    assert.equal(store.files[0].name, 'old'); assert.match(store.activeTab.queryError, /搜索失败/)
    assert.equal(store.activeTab.appliedQuery, applied)
    store.selectFile(1); store.selectAll()
    assert.equal(store.selectedCount, 0)
    fileApi.search = async () => response('new'); await store.search()
    assert.equal(store.activeTab.queryError, ''); assert.equal(store.files[0].name, 'new')
  })
  await test('R18: refresh keeps loaded depth and ignores unrelated workspaces', async () => {
    const store = useFileStore(); const tab = store.activeTab; tab.workspace = 'A'
    let calls = 0, limit = 0, restored = 0
    fileApi.search = async query => { calls++; limit = query.limit; return { files: Array.from({length: query.limit ?? 500}, (_, i) => ({id: i + 1, name: String(i), tag_ids: []})), total: 2000, has_more: true } }
    await store.search(); tab.files = Array.from({length: 1500}, (_, i) => ({id: i + 1, name: String(i), tag_ids: []}))
    store.registerScrollHooks({ capture: () => 7200, restore: value => { restored = value } })
    await store.refreshChangedPaths(['B/photo.jpg']); assert.equal(calls, 1)
    await store.refreshChangedPaths(['A/photo.jpg']); assert.equal(calls, 2)
    assert.equal(limit, 1500); assert.equal(restored, 7200); assert.equal(tab.files.length, 1500)
  })
  await test('R12: rename validates literal file names before submission', async () => {
    const { fileNameError } = await server.ssrLoadModule('/src/utils/fileNames.ts')
    for (const name of ['../x', 'a/b', 'C:bad', 'NUL.png', 'a.', ' a', 'x\u0000y']) assert.ok(fileNameError(name))
    for (const name of ['.gitignore', '设计参考.png', 'photo-01.JPG']) assert.equal(fileNameError(name), '')
  })
  await test('DLG-08 / UI-08-08: folder counts show the current level only, derived when the API omits it', async () => {
    const { directFileCount } = await server.ssrLoadModule('/src/utils/folderCount.ts')
    const leaf = { name: 'x', path: 'D:/ws/a/x', file_count: 4, is_expanded: false, children: [] }
    // 新接口：直接用 direct_file_count
    assert.equal(directFileCount({ ...leaf, direct_file_count: 4 }), 4)
    // 旧接口没有该字段：累计数减去直接子目录的累计数
    assert.equal(directFileCount({ name: 'a', path: 'D:/ws/a', file_count: 5, is_expanded: false, children: [leaf] }), 1)
    assert.equal(directFileCount(leaf), 4)
  })
  await test('UI-03: compact density is permanent and the old preference is cleared', async () => {
    // 先写入旧的开关偏好（含关掉过的用户），再创建 store
    storage.set('taghive:compact', 'false')
    const app = useAppStore()
    assert.equal('compactDensity' in app, false)
    assert.equal(storage.has('taghive:compact'), false)
    app.sidebarWidth = 300; await nextTick()
    assert.equal(storage.get('taghive:sidebar-width'), '300')
    assert.equal(storage.has('taghive:compact'), false)
  })
  await test('UI-03-08: card size presets and bounds share one range', async () => {
    const store = useFileStore()
    assert.equal(store.gridItemSize, GRID_SIZE_DEFAULT)
    assert.ok(GRID_SIZE_PRESETS.some(preset => preset.value === GRID_SIZE_DEFAULT))
    for (const { value } of GRID_SIZE_PRESETS) {
      assert.ok(value >= GRID_SIZE_MIN && value <= GRID_SIZE_MAX)
      assert.equal((value - GRID_SIZE_MIN) % GRID_SIZE_STEP, 0)
    }
    store.setGridItemSize(999); assert.equal(store.gridItemSize, GRID_SIZE_MAX)
    store.setGridItemSize(10); assert.equal(store.gridItemSize, GRID_SIZE_MIN)
    // 面板按点击开合：参考按钮不能再手动取反，否则点开即关；密度开关已移除
    const { readFile } = await import('node:fs/promises')
    const layout = await readFile(new URL('../src/views/MainLayout.vue', import.meta.url), 'utf8')
    const popover = layout.slice(layout.lastIndexOf('<el-popover', layout.indexOf('class="size-slider-panel"')), layout.indexOf('class="size-slider-panel"'))
    assert.match(popover, /trigger="click"/); assert.match(popover, /v-model:visible="sizeSliderVisible"/)
    assert.doesNotMatch(popover, /@click="sizeSliderVisible/)
    assert.doesNotMatch(layout, /compactDensity|density-compact|<el-switch[^>]*紧凑密度/)
  })
  await test('R01/R08: sorting retains names and tags of selections beyond the loaded page', async () => {
    const store = useFileStore()
    fileApi.search = async () => ({ files: [{ id: 1, name: 'original', tag_ids: [3] }], total: 1000, has_more: true })
    await store.search(); store.selectFile(1)
    fileApi.search = async () => ({ files: [{ id: 2, name: 'sorted-first', tag_ids: [] }], total: 1000, has_more: true })
    await store.search({ sort_by: 'size' })
    assert.equal(store.selectedFiles[0].name, 'original')
    assert.equal(store.hiddenSelectedCount, 1)
    store.addTagsToFile(1, [5]); assert.deepEqual(store.selectedFiles[0].tag_ids, [3, 5])
    store.removeFile(1); assert.equal(store.selectedCount, 0)
    assert.equal(store.activeTab.selectedRecords.size, 0)
  })
  await test('UI-03-05: changing the sort also re-sorts the other tabs once they are opened', async () => {
    const store = useFileStore(), queries = []
    const flush = () => new Promise(resolve => setImmediate(resolve))
    let gate = null
    fileApi.search = async query => {
      queries.push(query.sort_by)
      const name = query.sort_by
      if (gate) await gate.promise
      return { files: [{ id: 1, name, tag_ids: [] }], total: 1, has_more: false }
    }
    store.setBrowseMode('all'); await store.reloadCurrentView()
    const first = store.activeTabId
    const second = await store.addTab(); await store.reloadCurrentView()
    assert.equal(store.files[0].name, 'name')
    // 只重载当前标签页，另一个等切过去再加载，且只加载一次
    queries.length = 0
    store.setSort('duration', true); await flush()
    assert.deepEqual(queries, ['duration'])
    await store.switchTab(first)
    assert.equal(store.files[0].name, 'duration'); assert.deepEqual(queries, ['duration', 'duration'])
    await store.switchTab(second); assert.equal(queries.length, 2)
    // 切走时还在途中的旧排序请求返回后，不能让标签页停在旧顺序
    gate = deferred()
    const stale = store.reloadCurrentView(), released = gate
    gate = null
    await store.switchTab(first)
    store.setSort('size', false); await flush()
    released.resolve(); await stale
    await store.switchTab(second)
    assert.equal(store.files[0].name, 'size'); assert.equal(store.activeTab.isLoading, false)
  })
  // 直接运行 Vue SFC 的实际 setup/actions；SSR 上下文不挂载 UI，不访问真实文件。
  const setupActions = async path => {
    const { default: component } = await server.ssrLoadModule(path)
    const app = createSSRApp({}); app.provide(ssrContextKey, { modules: new Set() })
    const scope = effectScope(), previousWarn = console.warn
    let state
    try { console.warn = () => {}; state = app.runWithContext(() => scope.run(() => component.setup({}, { expose() {} }))) }
    finally { console.warn = previousWarn }
    return { state, stop: () => scope.stop() }
  }
  await test('background probe stays visible and cancellable after leaving duration sort', async () => {
    const { apiClient } = await server.ssrLoadModule('/src/api/client.ts')
    // 先加载组件，避免 Vite 自身的模块加载被测试用定时器替换影响。
    await server.ssrLoadModule('/src/components/BackgroundTasks.vue')
    const store = useFileStore()
    const previous = { get: apiClient.get, post: apiClient.post, delete: apiClient.delete, setTimeout: globalThis.setTimeout, clearTimeout: globalThis.clearTimeout }
    const timers = new Map()
    let timerId = 0, cancelled = 0, reloaded = 0, statusReads = 0, component
    let job = { running: false, processed: 0, total: 0, failed: 0 }
    store.sortBy = 'duration'
    store.refreshChangedPaths = async () => { reloaded++ }
    apiClient.get = async () => { statusReads++; return { ...job } }
    apiClient.post = async url => url === '/api/media/coverage'
      ? { known: 4, probed: 4, total: 10 }
      : (job = { running: true, processed: 1, total: 6, failed: 0, task_id: 'a' })
    apiClient.delete = async () => { cancelled++; job = { ...job, running: false } }
    globalThis.setTimeout = callback => { const id = ++timerId; timers.set(id, callback); return id }
    globalThis.clearTimeout = id => timers.delete(id)
    try {
      component = await setupActions('/src/components/BackgroundTasks.vue')
      const { state } = component
      await state.refresh()
      assert.equal(state.coverage.value.known, 4)
      await state.start()
      assert.equal(state.job.value.running, true)
      store.sortBy = 'name'; await nextTick(); await state.refresh()
      assert.equal(state.showDuration.value, true)
      assert.match(state.summary.value, /补探测 1 \/ 6/)
      assert.equal(timers.size, 1)
      await state.cancel()
      assert.equal(cancelled, 1); assert.equal(reloaded, 1)
      assert.equal(state.showDuration.value, false)
      for (const [id, callback] of [...timers]) { timers.delete(id); await callback() }
      assert.equal(timers.size, 0)
      const idleReads = statusReads
      store.activeTab.searchText = 'ordinary search'; await nextTick()
      assert.equal(statusReads, idleReads)
      store.startScanning(); job.running = true; await state.refresh()
      assert.match(state.summary.value, /任务 · 2/)
    } finally {
      component?.stop()
      globalThis.setTimeout = previous.setTimeout; globalThis.clearTimeout = previous.clearTimeout
      apiClient.get = previous.get; apiClient.post = previous.post; apiClient.delete = previous.delete
    }
  })
  await test('UI-05: sorting by duration probes the current scope by itself and re-sorts the list', async () => {
    const { apiClient } = await server.ssrLoadModule('/src/api/client.ts')
    const { wsClient } = await server.ssrLoadModule('/src/api/websocket.ts')
    await server.ssrLoadModule('/src/components/BackgroundTasks.vue')
    const store = useFileStore()
    const previous = { get: apiClient.get, post: apiClient.post, delete: apiClient.delete, setTimeout: globalThis.setTimeout, clearTimeout: globalThis.clearTimeout, now: Date.now }
    const timers = new Map(), launched = []
    let timerId = 0, cancelled = 0, reloaded = 0, component, launchError = null, launchGate = null, clock = 0
    Date.now = () => clock
    let job = { running: false, processed: 0, total: 0, failed: 0 }
    let cover = { known: 1, probed: 1, total: 5 }
    const settle = () => new Promise(resolve => setImmediate(resolve))
    // 触发下一次轮询，返回它原定的间隔
    const poll = async () => {
      assert.equal(timers.size, 1)
      const [[id, { callback, delay }]] = [...timers]
      timers.delete(id); await callback(); await settle()
      return delay
    }
    const finish = value => { job = { ...job, running: false, processed: job.total, failed: value.total - value.probed }; cover = value }
    store.sortBy = 'name'
    store.refreshChangedPaths = async () => { reloaded++ }
    apiClient.get = async () => ({ ...job })
    apiClient.post = async (url, body) => {
      if (url === '/api/media/coverage') return { ...cover }
      if (launchError) throw launchError
      launched.push(body)
      if (launchGate) await launchGate.promise
      return (job = { running: true, processed: 0, total: cover.total - cover.probed, failed: 0, task_id: `t${launched.length}` })
    }
    apiClient.delete = async () => { cancelled++; job = { ...job, running: false } }
    globalThis.setTimeout = (callback, delay) => { const id = ++timerId; timers.set(id, { callback, delay }); return id }
    globalThis.clearTimeout = id => timers.delete(id)
    try {
      component = await setupActions('/src/components/BackgroundTasks.vue')
      const { state } = component
      await settle()
      assert.equal(launched.length, 0, '其他排序不读时长')

      // 切到时长排序：不点任何文件也开始补探测，跑完后列表重排
      store.sortBy = 'duration'; await nextTick(); await settle()
      assert.equal(launched.length, 1); assert.equal(state.job.value.running, true)
      // 只改升降序不算换范围，不打断正在跑的任务
      store.sortDesc = !store.sortDesc
      store.activeTab.searchQuery = { ...store.activeTab.searchQuery, sort_by: 'duration', sort_desc: store.sortDesc, offset: 0 }
      await nextTick(); await poll()
      assert.equal(cancelled, 0); assert.equal(launched.length, 1); assert.equal(reloaded, 0)
      // 任务较长时隔一段时间重排一次，没有新读到的时长就不重排
      for (let i = 0; i < 12; i++) await poll()
      assert.equal(reloaded, 0)
      cover = { known: 3, probed: 3, total: 5 }
      await poll(); assert.equal(reloaded, 1)
      await poll(); assert.equal(reloaded, 1)
      // 有两个文件不可达：跑完重排，再试一遍仍无进展后不再重复启动
      finish({ known: 3, probed: 3, total: 5 })
      await poll(); assert.equal(reloaded, 2); assert.equal(launched.length, 2)
      finish(cover)
      await poll(); assert.equal(launched.length, 2); assert.equal(reloaded, 2, '一个也没读到时不重排')
      await poll(); await poll(); assert.equal(launched.length, 2)
      // 盘接回来后计数不变，过一分钟自动重试
      clock += 60_000; await poll(); assert.equal(launched.length, 3)
      finish(cover); await poll(); assert.equal(launched.length, 3)
      // 读取途中文件又被写入，没有写库：收到变化事件后立即再读，不等一分钟
      wsClient.emit('file_changed', { path: 'x.mp4' })
      await poll(); assert.equal(launched.length, 4)
      finish(cover); await poll(); assert.equal(launched.length, 4)
      launched.length = 2
      // 扫描带来新文件：扫描期间不启动，结束后自动补上
      store.startScanning(); cover = { known: 3, probed: 3, total: 6 }
      await poll(); assert.equal(launched.length, 2)
      store.completeScanning(); await poll(); assert.equal(launched.length, 3)

      // 换范围：取消旧范围的任务，尽快为新范围启动
      store.activeTab.searchText = 'other'; await nextTick(); await settle()
      assert.equal(cancelled, 1); assert.equal(launched.length, 3)
      assert.equal(await poll(), 300)
      assert.equal(launched.length, 4); assert.equal(launched[3].text, 'other')

      // 用户取消后不再自动启动，换范围也一样；重新切到时长排序才恢复
      await state.cancel(); await settle()
      assert.equal(cancelled, 2)
      await poll(); assert.equal(launched.length, 4)
      store.activeTab.searchText = ''; await nextTick(); await settle()
      assert.equal(launched.length, 4)
      store.sortBy = 'name'; await nextTick(); await settle()
      assert.equal(timers.size, 0)
      store.sortBy = 'duration'; await nextTick(); await settle()
      assert.equal(launched.length, 5)

      // 两次查询之间就跑完的任务也要重排
      const before = reloaded
      finish({ known: 6, probed: 6, total: 6 }); await poll()
      assert.equal(reloaded, before + 1); assert.equal(launched.length, 5)
      // 启动失败不算尝试过，下一次查询重试
      cover = { known: 6, probed: 6, total: 7 }; launchError = new Error('offline')
      await poll(); assert.equal(launched.length, 5); assert.match(state.error.value, /启动失败/)
      launchError = null; await poll(); assert.equal(launched.length, 6)

      // 新复制进来的视频没写完就被读过一次：写完后计数回到旧值，仍要再读
      finish({ known: 6, probed: 7, total: 7 }); await poll()
      cover = { known: 6, probed: 6, total: 7 }; await poll()
      assert.equal(launched.length, 7)
      finish({ known: 7, probed: 7, total: 7 }); await poll()

      // 启动请求还没返回就切走排序：任务仍被跟踪，结束后入口隐藏
      cover = { known: 7, probed: 7, total: 8 }; launchGate = deferred()
      const [[id, { callback }]] = [...timers]; timers.delete(id)
      const pending = callback(); await settle(); assert.equal(launched.length, 8)
      store.sortBy = 'name'; await nextTick(); await settle(); assert.equal(timers.size, 0)
      launchGate.resolve(); await pending
      assert.equal(state.showDuration.value, true); assert.equal(timers.size, 1)
      finish({ known: 8, probed: 8, total: 8 }); await poll()
      assert.equal(state.showDuration.value, false); assert.equal(timers.size, 0)
    } finally {
      Date.now = previous.now
      component?.stop()
      globalThis.setTimeout = previous.setTimeout; globalThis.clearTimeout = previous.clearTimeout
      apiClient.get = previous.get; apiClient.post = previous.post; apiClient.delete = previous.delete
    }
  })
  const silentSuccess = ElMessage.success, silentWarning = ElMessage.warning
  ElMessage.success = () => {}; ElMessage.warning = () => {}
  await test('detail follows the last clicked file during multi-selection, including media and tags', async () => {
    const store = useFileStore(), tags = useTagStore()
    store.activeTab.files = [
      { id: 1, name: 'first.jpg', path: '', size: 1024, type: 'image', tag_ids: [1] },
      { id: 2, name: 'second.mp4', path: '', size: 2048, type: 'video', tag_ids: [2] },
      { id: 3, name: 'third.mp4', path: '', size: 4096, type: 'video', tag_ids: [3] },
    ]
    tags.tags = [1, 2, 3].map(id => ({ id, name: `file-tag-${id}` }))
    tags.reloadTags = async () => {}
    const previousMediaInfo = fileApi.getMediaInfo
    const second = deferred(), third = deferred()
    fileApi.getMediaInfo = id => id === 2 ? second.promise : third.promise
    store.selectFile(1)
    const { state, stop } = await setupActions('/src/views/DetailPanel.vue')
    try {
      store.selectFile(2, true); await nextTick()
      assert.equal(store.selectedCount, 2); assert.equal(state.selectedFile.value.id, 2)
      assert.equal(state.mediaLoading.value, true)
      store.selectFile(3, true); await nextTick()
      second.resolve({ file_id: 2, duration: 22, width: 1920, height: 1080 }); await nextTick()
      assert.equal(state.mediaInfo.value, null)
      third.resolve({ file_id: 3, duration: 33, width: 1080, height: 1920 }); await nextTick()
      assert.equal(state.mediaInfo.value.file_id, 3)
      const { default: component } = await server.ssrLoadModule('/src/views/DetailPanel.vue')
      const app = createSSRApp(component).use(getActivePinia()).use(ElementPlus)
      app.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      app.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      app.config.warnHandler = () => {}
      const markup = await renderToString(app)
      assert.match(markup, /third\.mp4/); assert.match(markup, /1080 × 1920/)
      assert.match(markup, /\/api\/files\/3\/preview/); assert.match(markup, /file-tag-3/)
      assert.doesNotMatch(markup, /已选择 3 个文件|共同标签|部分文件拥有/)
      // UI-09：栏内没有关闭按钮（显隐只走工具栏）；路径行尾是两个图标按钮，气泡收着时不渲染
      assert.doesNotMatch(markup, /关闭详情/)
      // 根节点可聚焦：点栏内空白处时焦点留在详情栏里，Esc 照样能清空选择
      assert.match(markup, /<aside class="detail-panel" tabindex="-1"/)
      assert.match(markup, /class="path-actions"/)
      assert.match(markup, /aria-label="展开路径"/); assert.match(markup, /aria-label="复制路径"/)
      assert.doesNotMatch(markup, /path-popover-body|收起路径/)
      state.openTagDialog(); state.selectedTagIds.value = [5]
      const submitted = []
      fileApi.updateTags = async (id, update) => { submitted.push([id, update.mode, [...update.tag_ids]]) }
      await state.saveTags()
      assert.deepEqual(submitted[0], [3, 'add', [5]]); assert.deepEqual(store.selectedFiles[2].tag_ids, [5])
      assert.equal(store.selectedCount, 3); assert.deepEqual(store.files[0].tag_ids, [1])
    } finally { stop(); fileApi.getMediaInfo = previousMediaInfo }
  })
  await test('UI-09: the detail panel shows a minimal empty state without an active item', async () => {
    const store = useFileStore()
    // 路径留空：不登记可见路径，不出网
    store.activeTab.files = [{ id: 1, name: 'first.jpg', path: '', size: 1024, type: 'image', tag_ids: [] }]
    const render = async () => {
      const { default: component } = await server.ssrLoadModule('/src/views/DetailPanel.vue')
      const app = createSSRApp(component).use(getActivePinia()).use(ElementPlus)
      app.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      app.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      app.config.warnHandler = () => {}
      return renderToString(app)
    }
    const assertEmpty = markup => {
      assert.match(markup, /<aside class="detail-panel" tabindex="-1"/)
      assert.match(markup, /class="empty"/); assert.match(markup, /未选中文件/)
      // 只有一个小图标和一行字：不出大插图，也不渲染预览、属性和标签区
      assert.doesNotMatch(markup, /选择一个文件查看详情|el-empty|class="preview"|class="info"|tags-section|folder-detail/)
    }
    // 工作区视角与媒体库视角用同一句
    assertEmpty(await render())
    store.activeTab.browseMode = 'library'
    assertEmpty(await render())
    store.activeTab.browseMode = 'all'
    store.selectFile(1)
    const markup = await render()
    assert.doesNotMatch(markup, /未选中文件|class="empty"/); assert.match(markup, /first\.jpg/)
    store.clearSelection()
    assertEmpty(await render())
  })
  await test('UI-09: clearing the selection releases the preview video without unmounting', async () => {
    const store = useFileStore()
    store.activeTab.files = [1, 2, 3].map(id => ({ id, name: `${id}.mp4`, path: '', size: 1, type: 'video', tag_ids: [], width: 1920, height: 1080 }))
    // 记下对播放器的调用及顺序
    const fakeVideo = calls => ({
      pause: () => calls.push('pause'),
      removeAttribute: name => calls.push(`removeAttribute:${name}`),
      load: () => calls.push('load'),
    })
    store.selectFile(1)
    const { state, stop } = await setupActions('/src/views/DetailPanel.vue')
    try {
      const cleared = []
      state.videoRef.value = fakeVideo(cleared)
      store.clearSelection(); await nextTick()
      assert.deepEqual(cleared, ['pause', 'removeAttribute:src', 'load'])
      assert.ok(!state.selectedFile.value)
      // 键盘连续换选也要断开上一个文件的流
      store.selectFile(2); await nextTick()
      const switched = []
      state.videoRef.value = fakeVideo(switched)
      store.selectFile(3); await nextTick()
      assert.equal(state.selectedFile.value.id, 3)
      assert.deepEqual(switched, ['pause', 'removeAttribute:src', 'load'])
      const folder = []
      state.videoRef.value = fakeVideo(folder)
      // 选中目录让文件详情让位时同样释放
      store.activeTab.browseMode = 'explorer'
      store.activeTab.childDirs = [{ name: 'a', path: 'W/a', file_count: 0, cover_file_ids: [], cover_files: [], cover_path: null }]
      store.selectFolder('W/a'); await nextTick()
      assert.ok(!state.selectedFile.value); assert.deepEqual(folder, ['pause', 'removeAttribute:src', 'load'])
    } finally { stop() }
  })
  await test('R02: detail save freezes file and tag IDs across selection changes', async () => {
    const store = useFileStore(), tags = useTagStore()
    store.activeTab.files = [{ id: 1, name: 'a', type: 'image', tag_ids: [1] }, { id: 2, name: 'b', type: 'image', tag_ids: [2] }]
    store.selectFile(1); tags.reloadTags = async () => {}
    const { state, stop } = await setupActions('/src/views/DetailPanel.vue')
    try {
      state.openTagDialog(); state.selectedTagIds.value = [5]
      const request = deferred(), submitted = []
      fileApi.updateTags = async (id, update) => { submitted.push([id, update.mode, [...update.tag_ids]]); await request.promise }
      const saving = state.saveTags()
      store.selectFile(2); state.selectedTagIds.value = [8]; await nextTick()
      request.resolve(); await saving
      assert.deepEqual(submitted, [[1, 'add', [5]], [1, 'remove', [1]]])
      assert.deepEqual(store.files[0].tag_ids, [5]); assert.deepEqual(store.files[1].tag_ids, [2])
    } finally { stop() }
  })
  await test('R02: remove confirmation keeps the original file target', async () => {
    const store = useFileStore(), tags = useTagStore()
    store.activeTab.files = [{ id: 1, name: 'a', type: 'image', tag_ids: [1, 3] }, { id: 2, name: 'b', type: 'image', tag_ids: [2] }]
    store.selectFile(1); tags.reloadTags = async () => {}
    const { state, stop } = await setupActions('/src/views/DetailPanel.vue')
    const confirmation = deferred(), previousConfirm = ElMessageBox.confirm
    try {
      ElMessageBox.confirm = () => confirmation.promise
      let submitted
      fileApi.updateTags = async (id, update) => { submitted = { id, ...update } }
      const removing = state.confirmRemoveTag({ id: 1, name: 'one' })
      store.selectFile(2); confirmation.resolve(); await removing
      // 只提交要去掉的这一个：手里的清单过期时不会连带丢掉别的
      assert.deepEqual(submitted, { id: 1, tag_ids: [1], mode: 'remove' })
      assert.deepEqual(store.files[0].tag_ids, [3])
      assert.deepEqual(store.files[1].tag_ids, [2])
    } finally { ElMessageBox.confirm = previousConfirm; stop() }
  })
  await test('UI-09-04: the full path opens in a bubble that hides on leave, focus loss and file switches; UI-09-01 previews fill the width', async () => {
    const { apiClient } = await server.ssrLoadModule('/src/api/client.ts')
    const { resetThumbnailMemory } = await server.ssrLoadModule('/src/composables/useThumbnail.ts')
    resetThumbnailMemory()
    const store = useFileStore()
    store.activeTab.files = [
      { id: 1, name: 'tall.jpg', path: 'A/very/deep/folder/tall.jpg', size: 10, modified_at: 1, type: 'image', tag_ids: [], width: 600, height: 900 },
      { id: 2, name: 'b.jpg', path: 'A/b.jpg', size: 20, modified_at: 1, type: 'image', tag_ids: [] },
      { id: 3, name: 'notes.txt', path: 'A/notes.txt', size: 30, modified_at: 1, type: 'doc', tag_ids: [] },
    ]
    store.selectFile(1)
    // 定时器换成手动推进；可见路径登记的请求换成空回应，不出网
    const previous = { post: apiClient.post, setTimeout: globalThis.setTimeout, clearTimeout: globalThis.clearTimeout }
    const timers = new Map(); let timerId = 0
    apiClient.post = async () => ({})
    globalThis.location = { href: 'http://localhost/' }
    globalThis.setTimeout = (callback, delay) => { const id = ++timerId; timers.set(id, { callback, delay }); return id }
    globalThis.clearTimeout = id => { timers.delete(id) }
    // 只推进路径气泡的收起定时器（150ms），不碰缩略图可见路径的那个
    const runHideTimers = () => {
      for (const [id, timer] of [...timers]) if (timer.delay === 150 && timer.callback.name === 'hidePathPopover') { timers.delete(id); timer.callback() }
    }
    const { state, stop } = await setupActions('/src/views/DetailPanel.vue')
    try {
      // 旧的「展开路径」状态与关闭按钮都已去掉
      assert.equal('pathExpanded' in state, false)
      assert.equal('appStore' in state, false)
      assert.equal(state.pathPopoverVisible.value, false)
      // 点「展开路径」出现；鼠标移开后稍等收起
      state.togglePathPopover(); assert.equal(state.pathPopoverVisible.value, true)
      state.schedulePathHide(); runHideTimers()
      assert.equal(state.pathPopoverVisible.value, false)
      // 移进气泡（取消收起）就一直开着
      state.togglePathPopover(); state.schedulePathHide(); state.cancelPathHide(); runHideTimers()
      assert.equal(state.pathPopoverVisible.value, true)
      // 再点一次收起；收着时移开鼠标不排定时器
      state.togglePathPopover(); assert.equal(state.pathPopoverVisible.value, false)
      const before = timers.size; state.schedulePathHide(); assert.equal(timers.size, before)
      // Tab 到气泡以外的控件时收起；焦点去向为空（点在不可聚焦处）时交给鼠标移开那条路径
      state.togglePathPopover()
      state.handlePathFocusOut({ relatedTarget: null }); assert.equal(state.pathPopoverVisible.value, true)
      state.handlePathFocusOut({ relatedTarget: {} }); assert.equal(state.pathPopoverVisible.value, false)
      // 切换活动文件时收起
      state.togglePathPopover(); store.selectFile(2); await nextTick()
      assert.equal(state.pathPopoverVisible.value, false)

      // UI-09-01：图片预览取原比例 xl-fit；框的比例先用列表里的宽高，载入后改用真图的，夹在上下限之间
      store.selectFile(1); await nextTick()
      assert.match(state.previewUrl.value, /size=xl-fit/)
      assert.equal(state.hasMediaPreview.value, true)
      assert.equal(state.previewRatio.value, 600 / 900)
      const loaded = (width, height, url = state.previewUrl.value) => ({ target: { currentSrc: new URL(url, 'http://localhost/').href, naturalWidth: width, naturalHeight: height } })
      state.onPreviewImageLoad(loaded(1, 1))
      assert.equal(state.previewRatio.value, 600 / 900)
      assert.equal(state.thumb.status.value, 'pending')
      state.onPreviewImageLoad(loaded(800, 200, '/api/thumbnails/9?size=xl-fit&retry=0'))
      assert.equal(state.previewRatio.value, 600 / 900)
      state.onPreviewImageLoad(loaded(200, 800))
      assert.equal(state.previewRatio.value, 9 / 16)
      assert.equal(state.thumb.status.value, 'ready')
      state.onPreviewImageLoad(loaded(1600, 400))
      assert.equal(state.previewRatio.value, 21 / 9)
      // 换文件：比例回到新文件自己的（没有宽高时 16:9）；文档只显示类型图标
      store.selectFile(2); await nextTick()
      assert.equal(state.previewRatio.value, 16 / 9)
      store.selectFile(3); await nextTick()
      assert.equal(state.hasMediaPreview.value, false); assert.equal(state.previewUrl.value, '')
    } finally {
      stop()
      apiClient.post = previous.post
      globalThis.setTimeout = previous.setTimeout; globalThis.clearTimeout = previous.clearTimeout
      delete globalThis.location
    }
  })
  await test('UI-09/UI-08: layout FLIP helpers plan moves, keep the anchor row and notify listeners', async () => {
    const {
      planFlip, anchoredScrollTop, pickFlipAnchor, onBeforeLayoutShift, notifyBeforeLayoutShift,
      isSnapshotFresh, captureFlipRects, playFlip, retargetFlip, SNAPSHOT_TTL_MS,
    } = await server.ssrLoadModule('/src/utils/layoutFlip.ts')
    const at = (left, top) => ({ left, top })
    // 两边都有的给出反向位移，不到 1px 的忽略，只在新布局里出现的归入 enters
    const first = new Map([['f:1', at(10, 20)], ['f:2', at(200, 20)], ['f:3', at(400, 20.4)]])
    const last = new Map([['f:1', at(10, 20)], ['f:2', at(40, 300)], ['f:3', at(400.5, 20)], ['f:9', at(0, 0)]])
    const plan = planFlip(first, last)
    assert.deepEqual(plan.moves, [{ key: 'f:2', dx: 160, dy: -280 }])
    assert.deepEqual(plan.enters, ['f:9'])
    // 6 列变 5 列：序号 13 仍在第 2 行，滚动不变；序号 30 从第 5 行到第 6 行，加一个行高；页头高度差叠加；不小于 0
    assert.equal(anchoredScrollTop({ index: 13, oldColumns: 6, newColumns: 5, rowHeight: 200, scrollTop: 1000 }), 1000)
    assert.equal(anchoredScrollTop({ index: 30, oldColumns: 6, newColumns: 5, rowHeight: 200, scrollTop: 1000 }), 1200)
    assert.equal(anchoredScrollTop({ index: 30, oldColumns: 6, newColumns: 5, rowHeight: 200, scrollTop: 1000, beforeDelta: 34 }), 1234)
    assert.equal(anchoredScrollTop({ index: 30, oldColumns: 5, newColumns: 6, rowHeight: 200, scrollTop: 1100 }), 900)
    assert.equal(anchoredScrollTop({ index: 0, oldColumns: 5, newColumns: 6, rowHeight: 200, scrollTop: 10, beforeDelta: -40 }), 0)
    // 锚点：活动文件在快照里就用它，否则取最上一行最左边的
    assert.equal(pickFlipAnchor(first, 'f:3'), 'f:3')
    assert.equal(pickFlipAnchor(new Map([['f:5', at(300, 100)], ['f:6', at(20, 100.3)], ['f:7', at(0, 400)]]), 'f:99'), 'f:6')
    assert.equal(pickFlipAnchor(new Map(), null), null)
    // 通知：登记的回调收到时长，注销后不再收到
    const calls = []
    const off = onBeforeLayoutShift(duration => calls.push(duration))
    notifyBeforeLayoutShift(220); off(); notifyBeforeLayoutShift(320)
    assert.deepEqual(calls, [220])
    // 快照有效期
    const snap = { rects: new Map(), at: 1000, duration: 320 }
    assert.equal(isSnapshotFresh(snap, 1000 + SNAPSHOT_TTL_MS - 1), true)
    assert.equal(isSnapshotFresh(snap, 1000 + SNAPSHOT_TTL_MS), false)
    assert.equal(isSnapshotFresh(null), false)
    // 运行环境没有 Web Animations：不拍快照（退回淡入）
    assert.equal(captureFlipRects({ getBoundingClientRect: () => ({}), querySelectorAll: () => [] }), null)

    // 用假 DOM 走一遍：卡片的位置 = 布局位置 + 动画第 0 帧的位移（WAAPI 创建后立即生效）
    const animations = []
    const card = (key, left, top) => ({
      dataset: { flipKey: key }, layout: at(left, top), running: null,
      getBoundingClientRect() {
        const offset = this.running && !this.running.cancelled ? this.running.offset : at(0, 0)
        const x = this.layout.left + offset.left, y = this.layout.top + offset.top
        return { left: x, top: y, right: x + 100, bottom: y + 100 }
      },
      animate(frames, options) {
        const match = /translate\((-?[\d.]+)px, (-?[\d.]+)px\)/.exec(frames[0].transform ?? '')
        const animation = {
          key, frames, options, cancelled: false, listeners: [],
          offset: match ? at(Number(match[1]), Number(match[2])) : at(0, 0),
          cancel() { this.cancelled = true; this.listeners.forEach(fn => fn()) },
          addEventListener(type, fn) { if (type === 'cancel') this.listeners.push(fn) },
        }
        if (match) this.running = animation
        animations.push(animation)
        return animation
      },
    })
    const cards = [card('f:1', 0, 0), card('f:2', 120, 0), card('f:3', 0, 2000)]
    const root = {
      animate() {}, getBoundingClientRect: () => ({ left: 0, top: 0, right: 600, bottom: 400 }),
      querySelectorAll: () => cards,
    }
    const snapshot = captureFlipRects(root, 300)
    // 视口外太远的卡片不记
    assert.deepEqual([...snapshot.rects.keys()], ['f:1', 'f:2'])
    // 换列：f:2 换到下一行，新出现 f:4（在视口里，淡入）
    cards[1].layout = at(0, 120)
    cards.push(card('f:4', 120, 120))
    assert.equal(playFlip(root, snapshot), true)
    const move = animations.find(item => item.key === 'f:2')
    assert.deepEqual(move.offset, at(120, -120)); assert.equal(move.options.duration, 300)
    const fade = animations.find(item => item.key === 'f:4')
    assert.deepEqual(fade.frames, [{ opacity: 0 }, { opacity: 1 }])
    assert.equal(fade.options.fill, 'backwards')
    assert.equal(animations.some(item => item.key === 'f:1' || item.key === 'f:3'), false)
    // 同一帧里工具栏换成两行，整个文件区下移 40px：从最初快照的位置接着动，不露出跳变
    for (const item of cards) item.layout = at(item.layout.left, item.layout.top + 40)
    assert.equal(retargetFlip(root, 200), true)
    assert.equal(move.cancelled, true); assert.equal(fade.cancelled, false)
    const retarget = animations.filter(item => item.key === 'f:2').at(-1)
    assert.notEqual(retarget, move)
    assert.deepEqual(retarget.offset, at(120, -160)); assert.equal(retarget.options.duration, 200)
    // 位移都结束（或被撤掉）后不再重新瞄准
    for (const item of animations) if (item.frames[0].transform && !item.cancelled) item.cancel()
    assert.equal(retargetFlip(root, 200), false)
  })
  // ── UI-09-07 / UI-08-06：资源管理器的目录卡片可以选中，详情栏显示目录详情 ──
  const folderDir = (path, extra = {}) => ({
    name: path.split('/').pop(), path, file_count: 2, cover_file_ids: [7],
    cover_files: [{ id: 7, path: `${path}/1.jpg`, size: 1, modified_at: 1 }], cover_path: null, ...extra,
  })
  const explorerFiles = () => [
    { id: 1, name: 'a.jpg', path: 'W/a.jpg', size: 1, type: 'image', tag_ids: [] },
    { id: 2, name: 'b.jpg', path: 'W/b.jpg', size: 1, type: 'image', tag_ids: [] },
  ]
  await test('UI-09-07: folder and file selection are exclusive and decide the detail target', async () => {
    const store = useFileStore()
    const tab = store.activeTab
    tab.browseMode = 'explorer'; tab.childDirs = [folderDir('W/a')]; tab.files = explorerFiles()
    await nextTick()
    // 选目录清掉文件选择；目录不算 hasSelection（UI-07 只管文件），但算详情目标
    store.selectFile(1); store.selectFolder('W/a')
    assert.equal(store.selectedCount, 0); assert.equal(store.hasSelection, false); assert.equal(store.activeId, null)
    assert.equal(store.activeFolder.path, 'W/a'); assert.equal(store.hasDetailTarget, true)
    // 选文件清掉目录
    store.selectFile(1); assert.equal(store.activeFolder, null); assert.equal(store.hasDetailTarget, true)
    // Esc / 点空白处：一起清
    store.selectFolder('W/a'); store.clearSelection()
    assert.equal(store.activeFolder, null); assert.equal(store.hasDetailTarget, false)
    // Ctrl 框选在视图里直接往 selectedIds 里加：同样清掉目录
    store.selectFolder('W/a'); store.selectedIds.add(2); await nextTick()
    assert.equal(store.activeFolder, null); assert.equal(store.activeTab.activeDirPath, null)
    store.clearSelection()
    // 全选、只选一个外部文件、范围选择都清掉目录
    store.selectFolder('W/a'); store.selectAll(); assert.equal(store.activeFolder, null)
    store.clearSelection(); store.selectFolder('W/a'); store.selectExternalFile(explorerFiles()[1]); assert.equal(store.activeFolder, null)
    store.clearSelection(); store.selectFolder('W/a'); store.selectRange(1, 2); assert.equal(store.activeFolder, null)
    // 离开资源管理器模式就清掉，切回来也不会重新选中
    store.clearSelection(); store.selectFolder('W/a')
    store.setBrowseMode('tree'); await nextTick()
    assert.equal(store.activeFolder, null); assert.equal(store.activeTab.activeDirPath, null)
    store.setBrowseMode('explorer'); await nextTick(); assert.equal(store.activeFolder, null)
    // 不在当前层级目录卡片里的路径不算选中
    store.selectFolder('W/zzz'); assert.equal(store.activeFolder, null); assert.equal(store.hasDetailTarget, false)
    // 查询还没生效时不选（与选文件同一规则）
    tab.queryKey = 'pending'; store.selectFolder('W/a'); assert.equal(store.activeTab.activeDirPath, 'W/zzz')
  })
  await test('UI-09-07: entering another folder clears the folder selection, same-scope refresh keeps it unless the folder is gone', async () => {
    const store = useFileStore(); const tab = store.activeTab
    tab.browseMode = 'explorer'
    let dirs = [folderDir('W/a'), folderDir('W/b')], contentsCalls = 0
    folderApi.getContents = async () => { contentsCalls++; return { files: explorerFiles(), total: 2, has_more: false, dirs } }
    await store.loadFolderContents('W')
    store.selectFolder('W/a'); assert.equal(store.activeFolder.path, 'W/a')
    // 同一目录刷新：目录还在就保留
    await store.loadFolderContents('W'); assert.equal(store.activeFolder?.path, 'W/a')
    // 目录被移走、删除或改名：裁掉
    dirs = [folderDir('W/b')]; await store.loadFolderContents('W')
    assert.equal(store.activeTab.activeDirPath, null)
    // 进入别的目录（换了查询范围）：清掉
    store.selectFolder('W/b'); dirs = [folderDir('W/b/c')]
    await store.loadFolderContents('W/b')
    assert.equal(store.activeTab.activeDirPath, null); assert.equal(contentsCalls, 4)
  })
  await test('UI-09-07: changing a folder cover patches the cards of every tab in place', async () => {
    const store = useFileStore()
    store.activeTab.childDirs = [folderDir('W/a'), folderDir('W/b')]
    const other = createTab({ workspace: 'W', childDirs: [folderDir('W/a')] })
    store.tabs.set(other.id, other)
    store.patchChildDirCover('W/a', 'W/a/x.jpg')
    assert.equal(store.activeTab.childDirs[0].cover_path, 'W/a/x.jpg')
    assert.equal(store.activeTab.childDirs[1].cover_path, null)
    assert.equal(store.tabs.get(other.id).childDirs[0].cover_path, 'W/a/x.jpg')
    store.patchChildDirCover('W/a', null)
    assert.equal(store.activeTab.childDirs[0].cover_path, null)
    assert.equal(store.tabs.get(other.id).childDirs[0].cover_path, null)
  })
  await test('UI-09-07: the detail panel shows the selected folder instead of file details', async () => {
    const store = useFileStore(), app = useAppStore()
    app.workspaces = ['W']
    store.activeTab.browseMode = 'explorer'; store.activeTab.childDirs = [folderDir('W/相册')]
    store.activeTab.files = explorerFiles()
    const { apiClient } = await server.ssrLoadModule('/src/api/client.ts')
    const previous = { post: apiClient.post, getInfo: folderApi.getInfo }
    apiClient.post = async () => ({})
    folderApi.getInfo = () => new Promise(() => {})
    const render = async () => {
      const { default: component } = await server.ssrLoadModule('/src/views/DetailPanel.vue')
      const app = createSSRApp(component).use(getActivePinia()).use(ElementPlus)
      app.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      app.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      app.config.warnHandler = () => {}
      return renderToString(app)
    }
    // 去掉注释再断言：注释里提到的命令名不算界面上的
    const visible = markup => markup.replace(/<!--[\s\S]*?-->/g, '')
    try {
      store.selectFolder('W/相册')
      let markup = visible(await render())
      assert.match(markup, /class="folder-detail"/)
      assert.match(markup, /相册/); assert.match(markup, /aria-label="复制路径"/)
      // 封面区只有一个「更换封面」按钮；旧的「从目录中选择」「选择本地图片」「恢复默认」都收进了弹窗
      const section = markup.match(/<div class="folder-cover-section"[^>]*>([\s\S]*?)<\/div>/)[1]
      assert.equal((section.match(/<button/g) ?? []).length, 1)
      assert.match(section, /更换封面/)
      assert.doesNotMatch(markup, /从目录中选择|选择本地图片|恢复默认|自动拼图|自定义封面/)
      // 封面预览本身可点（也可用键盘）打开弹窗
      assert.match(markup, /<div class="folder-preview-box" role="button" tabindex="0" aria-disabled="false" aria-label="更换封面"/)
      // 拼图格子按 id 取原比例缩略图，没有深色边；只有一格时它铺满整个预览框，取大一档的 xl-fit
      assert.match(markup, /\/api\/thumbnails\/7\?size=xl-fit&[^"]*v=1-1/)
      assert.doesNotMatch(markup, /未选中文件/)
      // 有自定义封面：预览换成封面文件本身（xl-fit），封面区仍只有「更换封面」
      store.activeTab.childDirs[0].cover_path = 'W/相册/1.jpg'
      markup = visible(await render())
      assert.match(markup, /\/api\/thumbnails\/by-path\?path=[^"]*size=xl-fit/)
      assert.doesNotMatch(markup, /恢复默认|重置封面/)
      // 选了文件：回到文件详情
      store.selectFile(1)
      markup = await render()
      assert.doesNotMatch(markup, /folder-detail/); assert.match(markup, /a\.jpg/)
    } finally {
      // 拼图格子登记可见路径的请求在 150ms 后发出：等它落到桩上再恢复，不出网
      await new Promise(resolve => setTimeout(resolve, 200))
      apiClient.post = previous.post; folderApi.getInfo = previous.getInfo
    }
  })
  await test('UI-09-07 / DLG-09: folder detail opens the cover dialog, applies picks and resets in place; the dialog lists, searches and highlights media under the folder', async () => {
    const store = useFileStore(), app = useAppStore()
    app.workspaces = ['W']; app.activeWorkspace = ''
    const tab = store.activeTab
    tab.browseMode = 'explorer'; tab.childDirs = [folderDir('W/a', { cover_path: 'W/a/1.jpg' }), folderDir('W/b')]
    store.selectFolder('W/a')
    const { apiClient } = await server.ssrLoadModule('/src/api/client.ts')
    const previous = {
      post: apiClient.post, getInfo: folderApi.getInfo, clearCover: folderApi.clearCover, setCover: folderApi.setCover,
      getContents: folderApi.getContents, search: fileApi.search, warning: ElMessage.warning, window: globalThis.window,
    }
    const warnings = []
    apiClient.post = async () => ({})
    ElMessage.warning = text => { warnings.push(text) }
    const infos = {}
    folderApi.getInfo = path => { infos[path] = deferred(); return infos[path].promise }
    let contentsCalls = 0
    folderApi.getContents = async () => { contentsCalls++; return { files: [], total: 0, has_more: false, dirs: [] } }
    const flush = () => new Promise(resolve => setImmediate(resolve))
    const { state, stop } = await setupActions('/src/components/FolderDetail.vue')
    let dialog = null
    try {
      // 统计：先用卡片上的直接文件数，读到后显示子目录数与含子目录的文件数
      assert.equal(state.countText.value, '2 个文件 · 读取中…')
      infos['W/a'].resolve({ path: 'W/a', dir_count: 3, file_count: 2, deep_file_count: 12, deep_size: 2048, modified_at: 1 })
      await new Promise(resolve => setTimeout(resolve, 0))
      assert.equal(state.countText.value, '3 个子目录 · 2 个文件')
      assert.equal(state.deepText.value, '12 个文件 · 2 KB')
      // 快速换目录：旧目录迟到的统计被丢弃
      const slow = state.loadInfo('W/a'); const fast = state.loadInfo('W/b')
      infos['W/b'].resolve({ path: 'W/b', dir_count: 0, file_count: 1, deep_file_count: 1, deep_size: 1, modified_at: 1 })
      await fast
      infos['W/a'].resolve({ path: 'W/a', dir_count: 9, file_count: 9, deep_file_count: 9, deep_size: 9, modified_at: 1 })
      await slow
      assert.equal(state.info.value.path, 'W/b')

      // 「更换封面」按钮与点封面预览走同一个入口：打开弹窗，记下针对的目录；正在设封面时不开
      state.busy.value = true; state.openCoverPicker()
      assert.equal(state.showCoverPicker.value, false)
      state.busy.value = false; state.openCoverPicker()
      assert.equal(state.showCoverPicker.value, true); assert.equal(state.pickerDirPath.value, 'W/a')
      // 弹窗里点「重置封面」：关窗，去掉自定义封面，就地改写目录卡片，不整页重载
      let cleared
      folderApi.clearCover = async path => { cleared = path }
      await state.handleCoverReset()
      assert.equal(state.showCoverPicker.value, false)
      assert.equal(cleared, 'W/a'); assert.equal(tab.childDirs[0].cover_path, null); assert.equal(contentsCalls, 0)
      // 弹窗里选定封面：关窗后设上；用后端返回的规范化路径；全局视图下按目录所在的工作区记
      let saved
      folderApi.setCover = async (folder, cover, workspace) => { saved = { folder, cover, workspace }; return { folder_path: 'W/a', cover_path: 'W/a/x.jpg' } }
      state.openCoverPicker()
      await state.handleCoverPick('W\\a\\x.jpg')
      assert.equal(state.showCoverPicker.value, false)
      assert.deepEqual(saved, { folder: 'W/a', cover: 'W\\a\\x.jpg', workspace: 'W' })
      assert.equal(tab.childDirs[0].cover_path, 'W/a/x.jpg'); assert.equal(contentsCalls, 0)

      // DLG-09 弹窗本身：打开时列出目录里（含子目录）的图片与视频，最多 200 个，按名称排
      const { default: coverDialog } = await server.ssrLoadModule('/src/components/FolderCoverDialog.vue')
      const queries = []
      fileApi.search = async q => {
        queries.push(q)
        return { files: [
          { id: 9, name: '3.jpg', path: 'W\\a\\SUB\\3.jpg', size: 1, type: 'image', tag_ids: [] },
          { id: 10, name: '4.mp4', path: 'W/a/4.mp4', size: 1, type: 'video', tag_ids: [] },
        ], total: 300, has_more: true }
      }
      const props = reactive({ modelValue: false, folderPath: 'W/a', coverPath: 'W/a/sub/3.jpg', busy: false })
      const emitted = []
      const dialogApp = createSSRApp({}); dialogApp.provide(ssrContextKey, { modules: new Set() })
      const scope = effectScope(), previousWarn = console.warn
      try { console.warn = () => {}; dialog = dialogApp.runWithContext(() => scope.run(() => coverDialog.setup(props, { expose() {}, emit: (...args) => emitted.push(args) }))) }
      finally { console.warn = previousWarn }
      dialog.stop = () => scope.stop()
      assert.deepEqual(queries, [])
      props.modelValue = true; await nextTick(); await flush()
      assert.equal(queries.length, 1)
      assert.equal(queries[0].root, 'W/a'); assert.deepEqual(queries[0].types, ['image', 'video'])
      assert.equal(queries[0].limit, 200); assert.equal(queries[0].sort_by, 'name'); assert.equal(queries[0].text, undefined)
      assert.equal(dialog.files.value.length, 2); assert.equal(dialog.truncated.value, true)
      assert.equal(dialog.noteText.value, '只列出按名称排在前面的 200 个')
      // 当前封面高亮：路径比较不分斜杠方向与大小写；看得出图片在哪个子目录里
      assert.equal(dialog.isCurrent(dialog.files.value[0]), true); assert.equal(dialog.isCurrent(dialog.files.value[1]), false)
      assert.equal(dialog.relativeName(dialog.files.value[0]), 'SUB/3.jpg'); assert.equal(dialog.relativeName(dialog.files.value[1]), '4.mp4')
      // 有自定义封面才能重置
      assert.equal(dialog.canReset.value, true)
      props.coverPath = null; assert.equal(dialog.canReset.value, false); assert.equal(dialog.isCurrent(dialog.files.value[0]), false)
      // 搜索框：防抖后按名称到后端重查，不受前 200 个的限制
      dialog.keyword.value = ' 封面 '; await nextTick()
      await new Promise(resolve => setTimeout(resolve, 260))
      assert.equal(queries.length, 2); assert.equal(queries[1].text, '封面'); assert.equal(queries[1].root, 'W/a')
      fileApi.search = async () => ({ files: [], total: 0, has_more: false })
      dialog.keyword.value = 'none'; await nextTick()
      await new Promise(resolve => setTimeout(resolve, 260))
      assert.equal(dialog.emptyText.value, '没有匹配的图片或视频')
      // 从本地选择图片：只认图片与视频的扩展名，选中后以 / 分隔的路径交给父组件
      assert.equal(dialog.isCoverFile('C:\\相册\\封面.JPG'), true)
      assert.equal(dialog.isCoverFile('D:/a/clip.mkv'), true)
      assert.equal(dialog.isCoverFile('D:/a/notes.txt'), false)
      assert.equal(dialog.isCoverFile('D:/a.jpg/noext'), false)
      let chosen = 'C:\\相册\\封面.JPG'
      globalThis.window = { addEventListener() {}, removeEventListener() {}, __TAURI_INTERNALS__: { invoke: async () => chosen } }
      await dialog.chooseLocal()
      assert.deepEqual(emitted, [['pick', 'C:/相册/封面.JPG']])
      chosen = 'D:/a/notes.txt'; await dialog.chooseLocal()
      assert.equal(emitted.length, 1); assert.deepEqual(warnings, ['请选择图片或视频文件'])

      // Ctrl+V 粘贴图片：先进 1:1 裁剪区，确认后裁出来上传进 covers/，再把上传图的路径交给父组件
      const { libraryApi } = await server.ssrLoadModule('/src/api/library.ts')
      const previousUpload = libraryApi.uploadCover
      const uploads = []
      let uploadFailure = null
      libraryApi.uploadCover = async blob => {
        uploads.push(blob)
        if (uploadFailure) throw uploadFailure
        return { path: 'D:/data/covers/0123456789abcdef0123456789abcdef.png' }
      }
      try {
        assert.equal(dialog.uploadHint.value, 'Ctrl+V 粘贴图片')
        assert.deepEqual([...dialog.FOLDER_COVER_RATIO], [1, 1]); assert.equal(dialog.ratioLabel, '1:1')
        const png = new Blob([new Uint8Array(10)], { type: 'image/png' })
        const cropped = new Blob([new Uint8Array(4)], { type: 'image/png' })
        let prevented = 0
        const paste = (items, target = null, text = '') => ({
          target,
          clipboardData: { files: [], items, getData: () => text },
          preventDefault: () => { prevented += 1 },
        })
        const imageItem = blob => [{ kind: 'file', type: blob.type, getAsFile: () => blob }]
        // 只有文字：不拦截；搜索框里粘贴同时带位图的文字（Excel 单元格）：按文字粘贴
        dialog.handlePaste(paste([{ kind: 'string', type: 'text/plain', getAsFile: () => null }]))
        dialog.handlePaste(paste(imageItem(png), { tagName: 'INPUT', type: 'text' }, '封面'))
        assert.equal(prevented, 0); assert.equal(dialog.pending.value, null)
        // 粘贴图片：进裁剪区，不上传、不改封面，选图区隐藏
        dialog.handlePaste(paste(imageItem(png)))
        assert.equal(prevented, 1); assert.equal(dialog.pending.value.blob, png)
        assert.equal(dialog.cropping.value, true); assert.equal(uploads.length, 0); assert.equal(emitted.length, 1)
        assert.equal(dialog.uploadHint.value, '再按 Ctrl+V 可换一张')
        // 选框还没就位：确认不上传
        await dialog.confirmPending()
        assert.equal(uploads.length, 0); assert.ok(dialog.pending.value)
        // 选框就位：按选框导出，上传裁好的图，交出上传图路径，裁剪区清掉
        const exportTypes = []
        dialog.cropperRef.value = { ready: true, exportCrop: async type => { exportTypes.push(type); return cropped } }
        await dialog.confirmPending()
        assert.deepEqual(exportTypes, ['image/png']); assert.deepEqual(uploads, [cropped])
        assert.deepEqual(emitted.at(-1), ['pick', 'D:/data/covers/0123456789abcdef0123456789abcdef.png'])
        assert.equal(dialog.pending.value, null)
        // 取消：回到选图，不上传
        dialog.handlePaste(paste(imageItem(png)))
        dialog.cancelPending()
        assert.equal(dialog.pending.value, null); assert.equal(uploads.length, 1)
        // 空图：不进裁剪区，就地说明
        dialog.handlePaste(paste(imageItem(new Blob([], { type: 'image/png' }))))
        assert.equal(dialog.pending.value, null); assert.equal(dialog.uploadError.value, '图片是空的')
        // 后端拒绝：保留裁剪区、说明原因，可以重试
        dialog.handlePaste(paste(imageItem(png)))
        dialog.cropperRef.value = { ready: true, exportCrop: async () => cropped }
        uploadFailure = { response: { status: 415, data: { detail: '不是能识别的图片' } } }
        await dialog.confirmPending()
        assert.equal(dialog.uploadError.value, '不是能识别的图片'); assert.ok(dialog.pending.value)
        assert.equal(emitted.length, 2)
        // 解不了码：不裁剪，原样上传
        uploadFailure = null
        dialog.onPreviewError()
        assert.equal(dialog.cropping.value, false); assert.equal(dialog.cropReady.value, true)
        await dialog.confirmPending()
        assert.equal(uploads.at(-1), png); assert.equal(emitted.length, 3)
        // 上传进行中：不接受新的粘贴；期间关窗不再替用户改封面
        let release
        libraryApi.uploadCover = () => new Promise(resolve => { release = resolve })
        dialog.handlePaste(paste(imageItem(png)))
        dialog.cropperRef.value = { ready: true, exportCrop: async () => cropped }
        const confirming = dialog.confirmPending(); await flush()
        assert.equal(dialog.uploading.value, true)
        const other = new Blob([new Uint8Array(3)], { type: 'image/png' })
        dialog.handlePaste(paste(imageItem(other)))
        assert.equal(dialog.pending.value.blob, png)
        props.modelValue = false; await nextTick()
        release({ path: 'D:/data/covers/ffffffffffffffffffffffffffffffff.png' }); await confirming
        assert.equal(emitted.length, 3); assert.equal(dialog.pending.value, null); assert.equal(dialog.uploadError.value, '')
        props.modelValue = true; await nextTick(); await flush()
      } finally { libraryApi.uploadCover = previousUpload }
      // 关窗后清空，下次打开从头读
      props.modelValue = false; await nextTick()
      assert.deepEqual(dialog.files.value, []); assert.equal(dialog.truncated.value, false)
    } finally {
      dialog?.stop()
      stop()
      if (previous.window === undefined) delete globalThis.window; else globalThis.window = previous.window
      Object.assign(apiClient, { post: previous.post })
      Object.assign(folderApi, { getInfo: previous.getInfo, clearCover: previous.clearCover, setCover: previous.setCover, getContents: previous.getContents })
      fileApi.search = previous.search; ElMessage.warning = previous.warning
    }

    // 弹窗模板：标题「更换封面」，上传条左边「从本地选择图片…」、右端「重置封面」，搜索框，当前封面高亮带「当前」角标
    const { readFile } = await import('node:fs/promises')
    const template = await readFile(new URL('../src/components/FolderCoverDialog.vue', import.meta.url), 'utf8')
    assert.match(template, /title="更换封面"/)
    assert.match(template, /<div class="cover-upload-bar">[\s\S]*>从本地选择图片…<\/el-button>[\s\S]*>重置封面<\/el-button>/)
    assert.match(template, /placeholder="搜索图片或视频\.\.\."/)
    assert.match(template, /:class="\{ current: isCurrent\(file\) \}"/)
    assert.match(template, /<span v-if="isCurrent\(file\)" class="current-badge">当前<\/span>/)
    // 目录详情区：封面预览与「更换封面」按钮都打开这个弹窗
    const detail = await readFile(new URL('../src/components/FolderDetail.vue', import.meta.url), 'utf8')
    assert.match(detail, /class="folder-preview-box"[\s\S]*?@click="openCoverPicker"/)
    assert.match(detail, /@click="openCoverPicker">更换封面<\/el-button>/)
    assert.match(detail, /<FolderCoverDialog\s+v-model="showCoverPicker"/)
  })
  await test('UI-08-06 / CTX-02: folder cards select on a delayed single click and cover commands moved to the detail panel', async () => {
    const { readFile } = await import('node:fs/promises')
    const browser = await readFile(new URL('../src/views/BrowserView.vue', import.meta.url), 'utf8')
    const layout = await readFile(new URL('../src/views/MainLayout.vue', import.meta.url), 'utf8')
    // 单击延迟约 250ms 再选中，双击进入时取消
    assert.match(browser, /const FOLDER_CLICK_DELAY = 250/)
    assert.match(browser, /function handleExplorerOpenDir\(dir: ChildDir\) \{\s*\/\/[^\n]*\n\s*cancelFolderClick\(\)/)
    assert.match(browser, /@select="handleFolderClick"/)
    // 封面命令与 DLG-09 搬去了 UI-09-07；右键菜单只剩打开、在资源管理器中显示、更换封面…
    assert.doesNotMatch(browser, /showCoverPicker|chooseCoverFromFolder|chooseCoverFromLocal|clearDirCover|coverPickerThumb/)
    const menu = browser.slice(browser.indexOf(':virtual-ref="dirContextMenuTrigger"'), browser.indexOf('</el-popover>', browser.indexOf(':virtual-ref="dirContextMenuTrigger"')))
    assert.match(menu, /<span>打开<\/span>/); assert.match(menu, /<span>在资源管理器中显示<\/span>/); assert.match(menu, /<span>更换封面…<\/span>/); assert.doesNotMatch(menu, /封面设置/)
    // 详情栏停靠形态常开；抽屉形态下选中文件或目录时才显示
    assert.match(layout, /appStore\.detailPanelVisible && \(dockLayout\.value \|\| fileStore\.hasDetailTarget\)/)
  })
  // BrowserView 的 setup 能在 SSR 里跑：右键菜单锚点在 setup 里就建好，只需一个最小的 document；
  // emit 记下来，用来确认 Delete 没有在详情栏里触发删除
  const setupBrowserView = async () => {
    const { default: component } = await server.ssrLoadModule('/src/views/BrowserView.vue')
    const app = createSSRApp({}); app.provide(ssrContextKey, { modules: new Set() })
    const scope = effectScope(), previousWarn = console.warn, emitted = []
    let state
    try { console.warn = () => {}; state = app.runWithContext(() => scope.run(() => component.setup({}, { expose() {}, emit: (...args) => emitted.push(args) }))) }
    finally { console.warn = previousWarn }
    return { state, emitted, stop: () => scope.stop() }
  }
  // 测试用的定时器：只记下不执行，由测试决定何时触发；restore 换回真的
  const fakeTimers = () => {
    const previous = { setTimeout: globalThis.setTimeout, clearTimeout: globalThis.clearTimeout }
    const timers = new Map(); let timerId = 0
    globalThis.setTimeout = (callback, ms) => { const id = ++timerId; timers.set(id, { callback, ms }); return id }
    globalThis.clearTimeout = id => { timers.delete(id) }
    const pending = ms => [...timers.entries()].filter(([, timer]) => timer.ms === ms)
    const fire = ms => { for (const [id, timer] of pending(ms)) { timers.delete(id); timer.callback() } }
    return { timers, pending, fire, restore: () => Object.assign(globalThis, previous) }
  }
  // 模拟 closest：目标位于 classes 列出的祖先里（或本身就是这些元素）
  const fakeTarget = (...classes) => ({ closest: selector => selector.split(',').some(item => classes.includes(item.trim())) ? {} : null })
  const keyEvent = (key, target, extra = {}) => ({ key, target, repeat: false, ctrlKey: false, metaKey: false, shiftKey: false, preventDefault() {}, ...extra })
  // BrowserView 用到的浏览器全局量（document、window、requestAnimationFrame）：测试期间换成最小替身，返回恢复函数。
  // 恢复前先停掉组件、等排着的 nextTick 回调跑完（滚动恢复、FLIP 会在其中调用 requestAnimationFrame）
  const settle = () => new Promise(resolve => setImmediate(resolve))
  const fakeBrowserGlobals = () => {
    const names = ['document', 'window', 'requestAnimationFrame', 'cancelAnimationFrame']
    const previous = Object.fromEntries(names.filter(name => name in globalThis).map(name => [name, globalThis[name]]))
    globalThis.document ??= { createElement: () => ({ style: {} }), body: { appendChild() {}, classList: { add() {}, remove() {} } } }
    globalThis.requestAnimationFrame ??= () => 0
    globalThis.cancelAnimationFrame ??= () => {}
    return {
      // handleGridMouseDown 最后在 window 上挂 mousemove/mouseup；setup 期间不能有 window（会被当成浏览器环境）
      withWindow: () => { globalThis.window ??= { addEventListener() {}, removeEventListener() {} } },
      restore: async () => {
        await settle(); await settle()
        for (const name of names) { if (name in previous) globalThis[name] = previous[name]; else delete globalThis[name] }
      },
    }
  }
  await test('UI-09-01: video posters follow the selected cover and leave playback URLs intact', async () => {
    const store = useFileStore()
    const tab = store.activeTab
    tab.files = [
      { id: 1, name: 'a.mp4', path: 'W/a.mp4', type: 'video', width: 640, height: 360, tag_ids: [] },
      { id: 2, name: 'b.mkv', path: 'W/b.mkv', type: 'video', width: 640, height: 360, tag_ids: [], cover_path: 'W/b.jpg' },
    ]
    store.selectFile(1)
    const { state, stop } = await setupActions('/src/views/DetailPanel.vue')
    try {
      assert.match(state.videoPoster.value, /thumbnails\/1\/poster/)
      assert.match(state.previewUrl.value, /files\/1\/preview/)
      tab.browseMode = 'library'
      store.selectFile(2); await nextTick()
      const poster = () => new URL(state.videoPoster.value, 'http://localhost').searchParams
      assert.equal(poster().get('path'), 'W/b.jpg')
      assert.equal(poster().get('size'), 'xl-fit')
      tab.files[1].cover_path = 'W/新 封面.png'
      assert.equal(poster().get('path'), 'W/新 封面.png')
      tab.files[1].cover_path = null
      tab.files[1].cover_mode = 'thumbnail'
      assert.equal(poster().get('path'), 'W/b.mkv')
      assert.match(state.previewUrl.value, /files\/2\/transcode/)
      store.clearSelection(); await nextTick()
      assert.equal(state.videoPoster.value, undefined)
    } finally { stop() }
  })
  await test('DLG-06: release video before rename, submit once and restore preview on failure or success', async () => {
    const store = useFileStore()
    store.activeTab.files = [{ id: 1, name: 'a.mp4', path: 'W/a.mp4', type: 'video', width: 640, height: 360, tag_ids: [] }]
    store.selectFile(1)
    const browser = fakeBrowserGlobals()
    const view = await setupBrowserView()
    const detail = await setupActions('/src/views/DetailPanel.vue')
    const { state } = view
    const previous = { rename: fileApi.rename, error: ElMessage.error }
    const events = []
    try {
      ElMessage.error = message => events.push(message)
      store.reloadCurrentView = async () => events.push('refresh')
      detail.state.videoRef.value = {
        pause: () => events.push('pause'),
        removeAttribute: key => events.push('remove:' + key),
        load: () => events.push('load'),
      }
      state.handleGlobalKeyDown(keyEvent('F2', fakeTarget('.browser-view')))
      assert.equal(state.showRenameDialog.value, true)
      assert.equal(detail.state.previewVideoId.value, 1)
      state.renameNewName.value = 'b.mp4'
      fileApi.rename = async (id, name, options) => {
        assert.equal(options.withCover, false)
        events.push([id, name, detail.state.previewVideoId.value])
        throw { response: { data: { detail: '文件仍被占用' } } }
      }
      await Promise.all([state.confirmRename(), state.confirmRename()])
      assert.deepEqual(events, ['pause', 'remove:src', 'load', [1, 'b.mp4', null], '文件仍被占用'])
      assert.equal(state.showRenameDialog.value, true)
      assert.equal(detail.state.previewVideoId.value, 1)
      events.length = 0
      fileApi.rename = async id => events.push([id, detail.state.previewVideoId.value])
      await state.confirmRename()
      assert.deepEqual(events, ['pause', 'remove:src', 'load', [1, null], 'refresh'])
      assert.equal(state.showRenameDialog.value, false)
      assert.equal(detail.state.previewVideoId.value, 1)
      store.activeTab.browseMode = 'library'
      state.openRenameDialog()
      state.renameNewName.value = 'c.mp4'
      let sent
      fileApi.rename = async (...args) => { sent = args }
      await state.confirmRename()
      assert.deepEqual(sent, [1, 'c.mp4', { withCover: true }])
    } finally {
      fileApi.rename = previous.rename; ElMessage.error = previous.error
      detail.stop(); view.stop(); await browser.restore()
    }
  })
  await test('UI-08-06: a pending folder click stays on its tab and level, and file selections or navigation cancel it', async () => {
    const store = useFileStore()
    const tab = store.activeTab
    tab.workspace = 'W'; tab.browseMode = 'explorer'; tab.currentFolderPath = 'W'
    tab.childDirs = [folderDir('W/a'), folderDir('W/b')]; tab.files = explorerFiles()
    // 另一个标签页停在同一层级，已经选着一个文件
    const created = createTab({ workspace: 'W', browseMode: 'explorer', currentFolderPath: 'W' })
    store.tabs.set(created.id, created); store.tabOrder.push(created.id)
    const other = store.tabs.get(created.id)
    other.childDirs = [folderDir('W/a')]; other.files = explorerFiles(); other.selectedIds.add(2); other.activeId = 2
    await nextTick()
    const previousGetContents = folderApi.getContents
    const browser = fakeBrowserGlobals()
    const { state, emitted, stop } = await setupBrowserView()
    const clock = fakeTimers()
    const delay = state.FOLDER_CLICK_DELAY
    const click = path => state.handleFolderClick(folderDir(path), { detail: 1 })
    // 取出排着的目录单击；返回的函数模拟它到点触发（从定时器表里拿掉再执行回调）
    const takePending = () => { const [[id, timer]] = clock.pending(delay); return () => { clock.timers.delete(id); timer.callback() } }
    try {
      // 正常单击：到点后选中，作用在单击时的标签页上
      click('W/a'); assert.equal(clock.pending(delay).length, 1)
      clock.fire(delay); assert.equal(tab.activeDirPath, 'W/a'); assert.equal(store.activeFolder.path, 'W/a')
      store.clearSelection()

      // 250ms 内换了标签页：切换时直接作废；即便回调还是跑了，也不碰新标签页的选择
      click('W/a'); let run = takePending()
      store.activeTabId = other.id; await nextTick()
      assert.equal(clock.pending(delay).length, 0); assert.equal(state.folderClickTimer, null)
      run()
      assert.equal(other.activeDirPath, null); assert.deepEqual([...other.selectedIds], [2]); assert.equal(other.activeId, 2)
      assert.equal(tab.activeDirPath, null)
      store.activeTabId = tab.id; await nextTick()

      // 250ms 内离开资源管理器：作废，切回来也不会凭空选中
      click('W/a'); run = takePending()
      tab.browseMode = 'tree'; await nextTick()
      assert.equal(clock.pending(delay).length, 0)
      run(); assert.equal(tab.activeDirPath, null)
      tab.browseMode = 'explorer'; await nextTick(); assert.equal(store.activeFolder, null)

      // 目录已不在当前层级（换了层级、被移走）：到点作废
      click('W/b'); run = takePending()
      tab.childDirs = [folderDir('W/a')]
      run(); assert.equal(tab.activeDirPath, null)
      tab.childDirs = [folderDir('W/a'), folderDir('W/b')]

      // 进入/返回目录、面包屑跳转：导航一开始就取消
      folderApi.getContents = async () => ({ files: explorerFiles(), total: 2, has_more: false, dirs: [folderDir('W/a'), folderDir('W/b')] })
      click('W/a'); state.handleExplorerCrumbClick('W')
      assert.equal(clock.pending(delay).length, 0)
      await settle(); assert.equal(tab.activeDirPath, null)

      // 勾选框、Ctrl+A、文件格上的键盘选择：都以文件为准，取消排着的目录单击
      click('W/a'); state.handleCheckboxClick(1)
      assert.equal(clock.pending(delay).length, 0); assert.deepEqual([...tab.selectedIds], [1])
      store.clearSelection()
      click('W/a'); state.handleGlobalKeyDown(keyEvent('a', fakeTarget('.browser-view'), { ctrlKey: true }))
      assert.equal(clock.pending(delay).length, 0); assert.equal(store.selectedCount, 2)
      store.clearSelection()
      click('W/a'); await state.onExplorerFileKey(explorerFiles()[1], keyEvent(' ', fakeTarget('.explorer-file-cell')))
      assert.equal(clock.pending(delay).length, 0); assert.deepEqual([...tab.selectedIds], [2])
      store.clearSelection()
      assert.deepEqual(emitted, [])
    } finally {
      clock.restore(); stop()
      folderApi.getContents = previousGetContents
      await browser.restore()
    }
  })
  await test('UI-08-06 / UI-09: Esc also works inside the detail panel, clicking blank space clears folders in explorer list view', async () => {
    const store = useFileStore(), app = useAppStore()
    const tab = store.activeTab
    tab.workspace = 'W'; tab.browseMode = 'explorer'; tab.currentFolderPath = 'W'
    tab.childDirs = [folderDir('W/a')]; tab.files = explorerFiles()
    // 详情已启用：Esc 与点空白处只清空选择，不改这个开关
    app.detailPanelVisible = true
    await nextTick()
    const browser = fakeBrowserGlobals()
    const { state, emitted, stop } = await setupBrowserView()
    browser.withWindow()
    const clock = fakeTimers()
    const delay = state.FOLDER_CLICK_DELAY
    try {
      // 快捷键作用域：Delete、F2、Ctrl+A 只在文件区；Esc 另外在详情栏里生效；输入框、弹窗与浮层始终优先
      assert.equal(state.isShortcutTarget(fakeTarget('.browser-view'), 'Delete'), true)
      assert.equal(state.isShortcutTarget(fakeTarget('.detail-dock'), 'Escape'), true)
      for (const key of ['Delete', 'F2', 'a']) assert.equal(state.isShortcutTarget(fakeTarget('.detail-dock'), key), false, key)
      assert.equal(state.isShortcutTarget(fakeTarget(), 'Escape'), false)
      for (const blocker of ['input', 'textarea', 'select', '[contenteditable="true"]', '[role="dialog"]', '.el-dialog', '.el-overlay', '.el-popper']) {
        assert.equal(state.isShortcutTarget(fakeTarget('.detail-dock', blocker), 'Escape'), false, blocker)
        assert.equal(state.isShortcutTarget(fakeTarget('.browser-view', blocker), 'Escape'), false, blocker)
      }

      // 焦点在详情栏里（例如点了复制路径，或栏内空白处）：Esc 清空目录选择（不关详情；停靠形态下栏保持打开）
      store.selectFolder('W/a'); assert.equal(store.hasDetailTarget, true)
      state.handleGlobalKeyDown(keyEvent('Escape', fakeTarget('.detail-dock')))
      assert.equal(store.activeFolder, null); assert.equal(store.hasDetailTarget, false)
      assert.equal(app.detailPanelVisible, true)
      // 文件也一样；Delete 在详情栏里不删文件
      store.selectFile(1)
      state.handleGlobalKeyDown(keyEvent('Delete', fakeTarget('.detail-dock')))
      assert.deepEqual(emitted, []); assert.equal(store.selectedCount, 1)
      state.handleGlobalKeyDown(keyEvent('Escape', fakeTarget('.detail-dock')))
      assert.equal(store.selectedCount, 0); assert.equal(store.hasDetailTarget, false)
      assert.equal(app.detailPanelVisible, true)
      // 焦点在两处之外：不处理
      store.selectFile(1)
      state.handleGlobalKeyDown(keyEvent('Escape', fakeTarget()))
      assert.equal(store.selectedCount, 1)
      store.clearSelection()

      // 资源管理器总按卡片网格渲染：视图模式是列表时点空白处照样清掉目录选择、取消排着的单击
      state.scrollerRef.value = {
        scrollTop: 0, getBoundingClientRect: () => ({ left: 0, top: 0, right: 400, bottom: 400 }), querySelectorAll: () => [],
        addEventListener() {}, removeEventListener() {},
      }
      const mouseDown = () => state.handleGridMouseDown({ button: 0, target: fakeTarget(), clientX: 10, clientY: 10, ctrlKey: false, metaKey: false, preventDefault() {} })
      store.viewMode = 'list'
      store.selectFolder('W/a'); state.handleFolderClick(folderDir('W/a'), { detail: 1 })
      mouseDown()
      assert.equal(store.activeFolder, null); assert.equal(clock.pending(delay).length, 0)
      assert.equal(app.detailPanelVisible, true)
      // 其他模式的列表视图是虚拟列表，点空白处不在这里处理（不清选择）
      tab.browseMode = 'all'; await nextTick()
      store.selectFile(1); mouseDown(); assert.equal(store.selectedCount, 1)
    } finally {
      clock.restore(); stop()
      store.viewMode = 'grid'
      await browser.restore()
    }
  })
  await test('UI-04: adding a workspace or picking one in the honeycomb leaves a pinned tab alone', async () => {
    const store = useFileStore(), app = useAppStore()
    app.workspaces = ['A', 'B']; app.activeWorkspace = 'A'
    const tab = store.activeTab
    tab.workspace = 'A'; tab.browseMode = 'all'; tab.currentFolderPath = 'A'; tab.loaded = true
    tab.searchQuery = { text: 'kept' }
    const previousSearch = fileApi.search
    fileApi.search = async () => response('new')
    await nextTick()
    const browser = fakeBrowserGlobals()
    const { state, stop } = await setupBrowserView()
    // 等监听工作区的 watcher 触发、另开或切换标签页的整个流程走完
    const follow = async () => { await nextTick(); await settle(); await settle() }
    try {
      // 固定后 appStore 的工作区被换成 B（添加工作区走的就是这条路）：固定页原样不动，另开 B 的标签页
      assert.equal(store.pinnedTabStays('B', false), false)
      store.setTabPinned(tab.id, true)
      // 同样监听工作区的标签面板靠这个判断跳过清标签选择：去别处才算，留在原处不算
      assert.equal(store.pinnedTabStays('B', false), true); assert.equal(store.pinnedTabStays('', true), true)
      assert.equal(store.pinnedTabStays('A', false), false)
      app.switchWorkspace('B'); await follow()
      assert.equal(tab.workspace, 'A'); assert.equal(tab.currentFolderPath, 'A'); assert.equal(tab.pinned, true)
      assert.equal(tab.searchQuery.text, 'kept')
      assert.equal(store.tabList.length, 2)
      const opened = store.activeTab
      assert.notEqual(opened.id, tab.id)
      assert.equal(opened.workspace, 'B'); assert.equal(opened.currentFolderPath, 'B')
      assert.equal(opened.browseMode, 'all'); assert.equal(opened.pinned, false)
      assert.equal(app.activeWorkspace, 'B'); assert.equal(store.isSwitchingTab, false)

      // 回到固定页，在全局视图的蜂巢里点工作区 B：切到已有的那个标签页，不再新建
      await store.switchTab(tab.id); await follow()
      assert.equal(app.activeWorkspace, 'A')
      state.handleSwitchWorkspaceFromTree('B'); await follow()
      assert.equal(store.activeTabId, opened.id); assert.equal(store.tabList.length, 2)
      assert.equal(tab.workspace, 'A'); assert.equal(tab.searchQuery.text, 'kept')
      assert.equal(app.activeWorkspace, 'B'); assert.equal(store.isSwitchingTab, false)

      // 没固定的照旧原地改写
      await store.closeTab(opened.id); await follow()
      assert.equal(store.activeTabId, tab.id); assert.equal(app.activeWorkspace, 'A')
      store.setTabPinned(tab.id, false)
      app.switchWorkspace('B'); await follow()
      assert.equal(store.tabList.length, 1)
      assert.equal(tab.workspace, 'B'); assert.equal(tab.searchQuery.text, undefined)

      // 固定页自己的工作区已经不在清单里：固定失去意义，原地改写并取消固定
      tab.workspace = 'gone'; store.setTabPinned(tab.id, true)
      assert.equal(store.pinnedTabStays('A', false), false)
      app.switchWorkspace('A'); await follow()
      assert.equal(store.tabList.length, 1)
      assert.equal(tab.workspace, 'A'); assert.equal(tab.pinned, false)

      // 固定的空白标签页（还没有工作区）：照常补齐工作区，固定保留
      tab.workspace = ''; store.setTabPinned(tab.id, true)
      assert.equal(store.pinnedTabStays('B', false), false)
      app.switchWorkspace('B'); await follow()
      assert.equal(store.tabList.length, 1)
      assert.equal(tab.workspace, 'B'); assert.equal(tab.pinned, true)

      // 固定的全局视图页：还有工作区时算固定在全局视图，工作区全没了就不算
      tab.isGlobalView = true; app.isGlobalView = true; await follow()
      assert.equal(store.pinnedTabStays('B', false), true); assert.equal(store.pinnedTabStays('', true), false)
      app.workspaces = []
      assert.equal(store.pinnedTabStays('B', false), false)
    } finally {
      stop()
      fileApi.search = previousSearch
      await browser.restore()
    }
  })
  await test('UI-04: clicking the workspace a tab is already in does nothing, and the tab limit warns once', async () => {
    const { readFile } = await import('node:fs/promises')
    const layout = await readFile(new URL('../src/views/MainLayout.vue', import.meta.url), 'utf8')
    const tabsBar = await readFile(new URL('../src/components/BrowserTabsBar.vue', import.meta.url), 'utf8')
    const browser = await readFile(new URL('../src/views/BrowserView.vue', import.meta.url), 'utf8')
    const tagPanel = await readFile(new URL('../src/views/TagPanel.vue', import.meta.url), 'utf8')
    const bodyOf = (source, name) => {
      const start = source.indexOf(`function ${name}(`)
      assert.notEqual(start, -1, name)
      return source.slice(start, source.indexOf('\n}', start))
    }
    // 先看当前标签页是不是已经在目标处，再去找别的标签页：同工作区开了几个标签页时不跳到最前面那个
    for (const [name, place] of [
      ['handleSwitchWorkspace', "{ workspace: ws, isGlobalView: false }"],
      ['handleSetGlobalView', "{ workspace: '', isGlobalView: true }"],
    ]) {
      const body = bodyOf(layout, name)
      const guard = body.indexOf(`if (isTabAt(fileStore.activeTab, ${place})) return`)
      assert.notEqual(guard, -1, name)
      assert.ok(guard < body.indexOf('fileStore.tabList.find'), name)
      // 停在媒体库里时仍先走 leaveLibrary（固定与否由它分流）
      const leave = body.indexOf('fileStore.leaveLibrary(')
      assert.notEqual(leave, -1, name)
      assert.ok(leave < guard, name)
    }
    // 上限提示：侧栏一处、标签栏的 + 按钮与固定页改道两处，同文案都带 grouping，接连触发只显示一条
    const warnings = [layout, tabsBar].map(source => source.match(/ElMessage\.warning\(([^\n]*标签页数量已达上限[^\n]*)\)/g) ?? [])
    assert.deepEqual(warnings.map(found => found.length), [1, 1])
    for (const call of warnings.flat()) {
      assert.match(call, /grouping: true/)
      assert.match(call, /标签页数量已达上限（\$\{MAX_TABS\} 个），请先关闭部分标签页/)
    }
    assert.match(bodyOf(tabsBar, 'warnTabLimit'), /ElMessage\.warning\(/)
    assert.match(bodyOf(tabsBar, 'handleAdd'), /if \(atMax\.value\) \{\s*warnTabLimit\(\)/)
    assert.match(tabsBar, /watch\(\(\) => fileStore\.tabLimitHits, warnTabLimit\)/)
    // 标签面板监听工作区的 watcher 先于 BrowserView 的触发：固定页不跟过去时，不能先把它的标签选择清掉
    const tagWatcher = tagPanel.slice(tagPanel.indexOf('watch(() => appStore.currentWorkspace'))
    const stays = tagWatcher.indexOf("if (fileStore.pinnedTabStays(appStore.activeWorkspace || '', appStore.isGlobalView)) return")
    assert.notEqual(stays, -1)
    assert.ok(stays < tagWatcher.indexOf('tagStore.clearSelection()'))
    // 监听工作区的 watcher 与蜂巢里点工作区都先过固定这一关
    assert.match(browser, /fileStore\.followAppWorkspace\(ws \|\| appStore\.activeWorkspace \|\| '', global\)/)
    assert.match(bodyOf(browser, 'handleSwitchWorkspaceFromTree'), /^[^\n]*\n\s*\/\/[^\n]*\n\s*if \(fileStore\.divertPinnedTab\(\{ workspace: wsPath, isGlobalView: false \}\)\) return/)
  })
  await test('UI-09-07: folder statistics reload at once for a new folder, debounced when only the file count changes', async () => {
    const store = useFileStore()
    const tab = store.activeTab
    tab.browseMode = 'explorer'; tab.childDirs = [folderDir('W/a', { file_count: 2 })]
    store.selectFolder('W/a')
    const previousGetInfo = folderApi.getInfo
    const requests = []
    folderApi.getInfo = path => { const request = deferred(); requests.push({ path, request }); return request.promise }
    const { state, stop } = await setupActions('/src/components/FolderDetail.vue')
    const clock = fakeTimers()
    const stats = count => ({ path: 'W/a', dir_count: 1, file_count: count, deep_file_count: count + 10, deep_size: 1024, modified_at: 1 })
    try {
      // 选中目录：立即请求
      assert.equal(requests.length, 1); assert.equal(requests[0].path, 'W/a')
      requests[0].request.resolve(stats(2)); await settle()
      assert.equal(state.countText.value, '1 个子目录 · 2 个文件')
      // 扫描期间直接子文件数连续变化：只排一次约 1 秒的防抖重读
      tab.childDirs[0].file_count = 3; await nextTick()
      tab.childDirs[0].file_count = 4; await nextTick()
      assert.equal(requests.length, 1); assert.equal(clock.pending(1000).length, 1)
      clock.fire(1000); assert.equal(requests.length, 2); assert.equal(requests[1].path, 'W/a')
      // 重读期间保留已显示的统计，不闪回「读取中…」
      assert.equal(state.countText.value, '1 个子目录 · 2 个文件'); assert.equal(state.deepText.value, '12 个文件 · 1 KB')
      requests[1].request.resolve(stats(4)); await settle()
      assert.equal(state.countText.value, '1 个子目录 · 4 个文件')
      // 文件数没变（只是封面变了）：不重读
      tab.childDirs[0].cover_path = 'W/a/x.jpg'; await nextTick()
      assert.equal(clock.pending(1000).length, 0); assert.equal(requests.length, 2)
    } finally {
      clock.restore(); stop(); folderApi.getInfo = previousGetInfo
    }
  })
  await test('R08: batch delete continues after failure and retries only failures', async () => {
    const store = useFileStore()
    store.activeTab.files = [1,2,3,4].map(id => ({ id, name: String(id), type: 'image', tag_ids: [] }))
    store.selectFile(1); store.selectFile(2, true); store.selectFile(3, true)
    const { state, stop } = await setupActions('/src/components/BatchOperations.vue')
    try {
      state.confirmDelete(); store.selectFile(4); await nextTick()
      const calls = []; let fail = true
      fileApi.delete = async id => { calls.push(id); if (id === 2 && fail) throw new Error('blocked') }
      await state.deleteSelectedFiles()
      assert.deepEqual(calls, [1,2,3]); assert.deepEqual(state.targets.value.map(f => f.id), [2])
      assert.equal(state.failures.value.length, 1); assert.equal(state.submitting.value, false)
      fail = false; await state.deleteSelectedFiles()
      assert.deepEqual(calls, [1,2,3,2]); assert.equal(store.files[0].id, 4)
    } finally { stop() }
  })
  await test('API client resends only idempotent requests after a lost response, any request after 401', async () => {
    const { shouldRetry } = await server.ssrLoadModule('/src/api/client.ts')
    const lost = method => ({ config: { method }, code: 'ECONNABORTED' })
    // 超时或连接断开：写请求可能已在后端执行，重发会复制两份、导入两次
    for (const method of ['post', 'put', 'delete', 'patch', 'POST']) assert.equal(shouldRetry(lost(method)), false, method)
    for (const method of ['get', 'head', 'options', 'GET']) assert.equal(shouldRetry(lost(method)), true, method)
    assert.equal(shouldRetry({ config: {} }), true)
    // 401：请求在鉴权阶段就被拒绝，换凭据重发对任何方法都安全
    assert.equal(shouldRetry({ config: { method: 'post' }, response: { status: 401 } }), true)
    // 其他有响应的错误（含带 CORS 头的 500）一律不重发
    for (const status of [400, 404, 409, 500]) assert.equal(shouldRetry({ config: { method: 'get' }, response: { status } }), false, String(status))
    // 用 POST 传条件的只读查询显式标记后，没有响应也可以重发
    assert.equal(shouldRetry({ config: { method: 'post', retryOnNetworkError: true } }), true)
    // 前面的用例替换过 fileApi 上的方法，这里加载一份新的模块实例，测真实实现
    const { fileApi: realFileApi } = await server.ssrLoadModule('/src/api/files.ts?retry-check')
    const { apiClient } = await server.ssrLoadModule('/src/api/client.ts')
    const previousPost = apiClient.post
    const seen = []
    apiClient.post = async (url, body, config) => { seen.push([url, config?.retryOnNetworkError === true]); return {} }
    try {
      await realFileApi.search({ text: '' }); await realFileApi.resolvePaths(['D:/a.jpg'])
      await realFileApi.copy([1], 'D:/target')
    } finally { apiClient.post = previousPost }
    assert.deepEqual(seen, [['/api/files', true], ['/api/files/resolve', true], ['/api/files/copy', false]])
  })
  await test('write failures explain a lost response instead of resending and show backend details', async () => {
    const { writeErrorMessage } = await server.ssrLoadModule('/src/api/client.ts')
    assert.match(writeErrorMessage({ code: 'ECONNABORTED', config: { method: 'post' } }, '复制失败'), /^复制失败：请求没有得到响应，操作可能仍在后台进行/)
    assert.equal(writeErrorMessage({ response: { status: 409, data: { detail: '这次导入正在提交，请等待完成' } } }, '导入失败'), '这次导入正在提交，请等待完成')
    assert.equal(writeErrorMessage({ response: { status: 500, data: {} } }, '移动失败'), '移动失败')
  })
  await test('UI-02: the docked sidebar is separated by a hairline instead of a shadow cast over the middle column', async () => {
    const { readFile } = await import('node:fs/promises')
    const layout = await readFile(new URL('../src/views/MainLayout.vue', import.meta.url), 'utf8')
    const sidebar = layout.match(/\n\.sidebar \{([^}]*)\}/)[1]
    assert.doesNotMatch(sidebar, /box-shadow/)
    assert.match(sidebar, /border-right: 1px solid var\(--color-border\);/)
    // 窄窗横条形态不留右边线
    const narrow = layout.match(/@media \(max-width: 768px\) \{\s*\.sidebar \{([^}]*)\}/)[1]
    assert.match(narrow, /border-right: none;/)
  })
  await test('UI-08-10: dropped files and folders are read through entries, not disk paths', async () => {
    const { collectDroppedItems, isExternalFileDrag } = await server.ssrLoadModule('/src/utils/externalDrop.ts')
    const { TAG_DRAG_MIME } = await server.ssrLoadModule('/src/utils/drag.ts')
    const fileEntry = (name, broken = false) => ({
      isFile: true, name, file: (resolve, reject) => broken ? reject(new Error('gone')) : resolve({ name, size: 3 }),
    })
    // readEntries 分批返回，读到空数组才算完
    const dirEntry = (name, ...batches) => ({
      isFile: false, name, createReader: () => { let turn = 0; return { readEntries: resolve => resolve(batches[turn++] ?? []) } },
    })
    const item = entry => ({ kind: 'file', webkitGetAsEntry: () => entry, getAsFile: () => null })
    const items = [
      item(fileEntry('a.jpg')),
      item(dirEntry('相册', [fileEntry('b.jpg'), dirEntry('空'), fileEntry('.taghive.thepack')], [dirEntry('2024', [fileEntry('c.jpg'), fileEntry('坏', true)])])),
      { kind: 'string', webkitGetAsEntry: () => { throw new Error('not a file') } },
      // 取不到条目的（合成的拖拽数据）退回 File 对象
      { kind: 'file', webkitGetAsEntry: () => null, getAsFile: () => ({ name: 'loose.txt', size: 1 }) },
    ]
    const dataTransfer = { items }
    const reading = collectDroppedItems(dataTransfer)
    // drop 事件结束后条目就读不到了：顶层条目必须在调用当时同步取完
    items.length = 0
    const dropped = await reading
    assert.deepEqual(dropped.files.map(entry => [entry.dir, entry.file.name]), [
      ['', 'loose.txt'], ['', 'a.jpg'], ['相册', 'b.jpg'], ['相册/2024', 'c.jpg'],
    ])
    assert.deepEqual(dropped.folders, ['相册', '相册/空', '相册/2024'])
    assert.equal(dropped.unreadable, 1)
    // 不支持条目接口时用 files
    const plain = await collectDroppedItems({ files: [{ name: 'x.txt', size: 1 }] })
    assert.deepEqual(plain.files.map(entry => entry.file.name), ['x.txt'])
    assert.deepEqual(await collectDroppedItems(null), { files: [], folders: [], unreadable: 0 })

    const drag = types => ({ dataTransfer: { types } })
    assert.equal(isExternalFileDrag(drag(['Files'])), true)
    assert.equal(isExternalFileDrag(drag(['text/plain'])), false)
    // 应用内的标签拖拽、文件拖拽即使带着 Files 也不算外部拖入
    assert.equal(isExternalFileDrag(drag(['Files', TAG_DRAG_MIME])), false)
    assert.equal(isExternalFileDrag(drag(['Files', 'application/x-taghive-items'])), false)
  })
  await test('UI-08-10 / DLG-08: dropped items are copied into renamed folders, with failures, stop and cancel reported', async () => {
    const { useExternalImport } = await server.ssrLoadModule('/src/composables/useExternalImport.ts')
    const previous = { folders: fileApi.createUploadFolders, upload: fileApi.uploadFile }
    const file = (name, size = 10) => ({ name, size })
    const dropped = {
      files: [{ file: file('a.jpg'), dir: '' }, { file: file('b.jpg'), dir: '相册' }, { file: file('c.jpg'), dir: '相册/2024' }],
      folders: ['相册', '相册/2024'], unreadable: 0,
    }
    try {
      // 顶层目录被后端改名：文件写进改名后的目录
      const folderCalls = [], uploads = []
      fileApi.createUploadFolders = async (root, target, folders) => { folderCalls.push([root, target, folders]); return { roots: { 相册: '相册 (1)' } } }
      fileApi.uploadFile = async (root, target, source, options) => { options.onProgress(source.size / 2); uploads.push([root, target, source.name]); return {} }
      let state = useExternalImport()
      let outcome = await state.run(dropped, 'D:/ws', 'D:/ws/in/')
      assert.deepEqual(folderCalls, [['D:/ws', 'D:/ws/in/', ['相册', '相册/2024']]])
      assert.deepEqual(uploads.sort(), [
        ['D:/ws', 'D:/ws/in', 'a.jpg'], ['D:/ws', 'D:/ws/in/相册 (1)', 'b.jpg'], ['D:/ws', 'D:/ws/in/相册 (1)/2024', 'c.jpg'],
      ])
      assert.deepEqual(outcome, { copied: 3, failures: [], cancelled: false, stopped: '' })
      assert.deepEqual({ ...state.progress }, { total: 3, done: 3, bytesTotal: 30, bytesDone: 30 })
      assert.equal(state.running.value, false)

      // 只有文件、没有目录：不建目录
      folderCalls.length = 0
      await useExternalImport().run({ files: [{ file: file('a.jpg'), dir: '' }], folders: [], unreadable: 0 }, 'D:/ws', 'D:/ws')
      assert.deepEqual(folderCalls, [])

      // 单个文件失败不影响其余，失败的字节不计入进度
      fileApi.uploadFile = async (root, target, source, options) => {
        options.onProgress(4)
        if (source.name === 'b.jpg') throw { response: { status: 400, data: { detail: '文件名无效：b.jpg' } } }
        return {}
      }
      state = useExternalImport()
      outcome = await state.run(dropped, 'D:/ws', 'D:/ws')
      assert.equal(outcome.copied, 2); assert.equal(outcome.stopped, ''); assert.equal(outcome.cancelled, false)
      assert.deepEqual(outcome.failures, [{ name: '相册/b.jpg', reason: '文件名无效：b.jpg' }])
      assert.equal(state.progress.bytesDone, 20)

      // 磁盘已满：不再继续，不算用户取消
      const many = { files: Array.from({ length: 12 }, (_, index) => ({ file: file(`${index}.bin`), dir: '' })), folders: [], unreadable: 0 }
      let attempts = 0
      fileApi.uploadFile = async () => { attempts += 1; throw { response: { status: 507, data: { detail: '磁盘空间不足' } } } }
      outcome = await useExternalImport().run(many, 'D:/ws', 'D:/ws')
      assert.equal(outcome.stopped, '磁盘空间不足'); assert.equal(outcome.cancelled, false); assert.equal(outcome.copied, 0)
      assert.ok(attempts <= 3, `stopped after ${attempts} attempts`)

      // 连续没有响应：判定服务不可用
      attempts = 0
      fileApi.uploadFile = async () => { attempts += 1; throw { code: 'ERR_NETWORK' } }
      outcome = await useExternalImport().run(many, 'D:/ws', 'D:/ws')
      assert.equal(outcome.stopped, '本机服务没有响应'); assert.ok(attempts <= 5, `stopped after ${attempts} attempts`)

      // 建目录失败：一个文件也不传
      attempts = 0
      fileApi.createUploadFolders = async () => { throw { response: { status: 404, data: { detail: '目标目录不存在' } } } }
      outcome = await useExternalImport().run(dropped, 'D:/ws', 'D:/ws')
      assert.equal(outcome.stopped, '目标目录不存在'); assert.equal(attempts, 0)

      // 取消：传到一半的不算失败，已复制的保留，后面的不再开始
      fileApi.createUploadFolders = async () => ({ roots: {} })
      const gates = []
      fileApi.uploadFile = (root, target, source, options) => new Promise((resolve, reject) => {
        gates.push({ name: source.name, resolve })
        options.signal.addEventListener('abort', () => reject({ code: 'ERR_CANCELED' }))
      })
      state = useExternalImport()
      const pending = state.run(many, 'D:/ws', 'D:/ws')
      await new Promise(resolve => setTimeout(resolve, 0))
      assert.equal(gates.length, 3); assert.equal(state.running.value, true)
      gates[0].resolve({}); await new Promise(resolve => setTimeout(resolve, 0))
      state.cancel()
      outcome = await pending
      assert.equal(outcome.cancelled, true); assert.equal(outcome.copied, 1); assert.deepEqual(outcome.failures, [])
      assert.equal(gates.length, 4); assert.equal(state.running.value, false)
    } finally { fileApi.createUploadFolders = previous.folders; fileApi.uploadFile = previous.upload }
  })
  await test('UI-02-06 → UI-08-03: pointer drag assigns tags without native drag or accidental filtering', async () => {
    const { readFile } = await import('node:fs/promises')
    const panel = await readFile(new URL('../src/views/TagPanel.vue', import.meta.url), 'utf8')
    assert.match(panel, /@pointerdown="handleTagPointerDown/)
    assert.doesNotMatch(panel, /@dragstart|:draggable=/)
    const { activeDropFileId, dragTagMeta, tagPointer } = await server.ssrLoadModule('/src/utils/drag.ts')
    const { isExternalFileDrag } = await server.ssrLoadModule('/src/utils/externalDrop.ts')
    const store = useFileStore(), tags = useTagStore()
    store.activeTab.browseMode = 'explorer'
    store.activeTab.files = [1, 2, 3].map(id => ({ id, name: id + '.txt', tag_ids: [] }))
    store.selectFile(1); store.selectFile(2, true)
    const tag = { id: 7, name: '待处理', color: '#427eca' }
    tags.tags = [tag]
    const browser = fakeBrowserGlobals()
    const { state, stop } = await setupActions('/src/views/TagPanel.vue')
    const previous = { batchAssign: tagApi.batchAssign, getAll: tagApi.getAll, success: ElMessage.success }
    const calls = [], source = new EventTarget()
    let captured = false
    const highlights = []
    source.setPointerCapture = () => { captured = true }
    source.hasPointerCapture = () => captured
    source.releasePointerCapture = () => { captured = false }
    const start = () => state.handleTagPointerDown(tag, {
      pointerId: 1, isPrimary: true, button: 0, currentTarget: source,
      target: fakeTarget('.tag-item'), clientX: 0, clientY: 0,
    })
    const send = (type, x) => source.dispatchEvent(Object.assign(new Event(type), { pointerId: 1, clientX: x, clientY: 0 }))
    try {
      globalThis.window = new EventTarget()
      document.elementFromPoint = x => x > 0 ? {
        closest: selector => selector.endsWith('[data-file-id]') ? {
          dataset: { fileId: String(x / 10) }, animate: () => highlights.push(x / 10),
        } : null,
      } : null
      tagApi.getAll = async () => [tag]
      tagApi.batchAssign = async (files, ids) => { calls.push([files, ids]); return { success: true } }
      ElMessage.success = () => {}
      start(); send('pointermove', 2); send('pointerup', 2)
      assert.equal(state.tagDrag.didDrag(tag.id), false)
      assert.equal(calls.length, 0)

      start(); send('pointermove', 10)
      assert.equal(dragTagMeta.value.name, tag.name)
      assert.deepEqual(tagPointer.value, { x: 10, y: 0, dropped: false })
      assert.equal(activeDropFileId.value, 1)
      assert.equal(isExternalFileDrag({ dataTransfer: { types: ['Files'] } }), false)
      // 快速划到未选中的文件上松手，不能沿用悬停时的多选集合。
      send('pointerup', 30); await settle()
      state.handleTagItemClick({ tag }, {})
      assert.equal(tags.selectedTagIds.size, 0)
      assert.deepEqual(calls, [[[3], [7]]])
      assert.deepEqual(store.files.map(file => file.tag_ids), [[], [], [7]])
      assert.equal(activeDropFileId.value, null)
      assert.equal(captured, false)
      assert.deepEqual(tagPointer.value, { x: 30, y: 0, dropped: true })
      assert.deepEqual(highlights, [3])
      // 系统要求减少动态效果时，仍要完成批量写入。
      window.matchMedia = () => ({ matches: true })
      start(); send('pointermove', 20); send('pointerup', 20); await settle()
      assert.deepEqual(highlights, [3])
      delete window.matchMedia
      assert.deepEqual(calls[1], [[1, 2], [7]])
      assert.deepEqual(store.files.map(file => file.tag_ids), [[7], [7], [7]])

      for (const cancel of [
        () => send('pointerup', 0), () => send('pointercancel', 10), () => send('lostpointercapture', 10),
        () => window.dispatchEvent(new Event('blur')),
        () => window.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' })),
      ]) {
        start(); send('pointermove', 10); cancel(); send('pointerup', 10)
        assert.equal(dragTagMeta.value, null)
        assert.equal(activeDropFileId.value, null)
        assert.equal(tagPointer.value.dropped, false)
        assert.deepEqual(highlights, [3])
      }
      assert.equal(calls.length, 2)
    } finally {
      tagApi.batchAssign = previous.batchAssign; tagApi.getAll = previous.getAll
      ElMessage.success = previous.success
      stop(); await browser.restore()
    }
  })
  await test('UI-08: external drops are caught in the capture phase, copied by content and refused in libraries', async () => {
    const { readFile } = await import('node:fs/promises')
    const view = await readFile(new URL('../src/views/BrowserView.vue', import.meta.url), 'utf8')
    // 目录卡片的 dragover/drop 会 stopPropagation：外部拖入必须在捕获阶段接
    for (const binding of ['@dragenter.capture="handleExternalDragOver"', '@dragover.capture="handleExternalDragOver"', '@drop.capture="handleExternalDrop"']) {
      assert.ok(view.includes(binding), binding)
    }
    const blocked = view.match(/const externalDropBlocked = computed\(\(\) =>([\s\S]*?)\n\)/)[1]
    assert.match(blocked, /inLibraryView\.value/)
    assert.match(view, /const inLibraryView = computed\(\(\) => fileStore\.browseMode === 'library'\)/)
    const over = view.match(/function handleExternalDragOver\(event: DragEvent\) \{([\s\S]*?)\n\}/)[1]
    assert.match(over, /const refused = blocked \|\| externalDropTargetMissing\.value/)
    assert.match(over, /dropEffect = refused \? 'none' : 'copy'/)
    const drop = view.match(/async function handleExternalDrop\(event: DragEvent\) \{([\s\S]*?)\n\}/)[1]
    assert.ok(drop.indexOf('externalDropBlocked.value') < drop.indexOf('collectDroppedItems('), 'blocked check comes first')
    // WebView 不给磁盘路径：不再有按路径导入的调用
    assert.doesNotMatch(view, /importToDirectory|getDroppedFilePaths/)
    const main = await readFile(new URL('../src/main.ts', import.meta.url), 'utf8')
    assert.match(main, /installExternalDropGuard\(\)/)
    // 上传不设超时、不重发
    const { fileApi: realFileApi } = await server.ssrLoadModule('/src/api/files.ts?upload-check')
    const { apiClient } = await server.ssrLoadModule('/src/api/client.ts')
    const previousPost = apiClient.post
    let captured
    apiClient.post = async (url, body, config) => { captured = { url, body, config }; return {} }
    const source = { name: '片 段.mp4', size: 5, lastModified: 1700000000000 }
    try { await realFileApi.uploadFile('D:/ws', 'D:/ws/in', source) } finally { apiClient.post = previousPost }
    assert.equal(captured.url, '/api/files/upload'); assert.equal(captured.body, source)
    assert.deepEqual(captured.config.params, { root_path: 'D:/ws', target_dir: 'D:/ws/in', name: '片 段.mp4', modified_ms: 1700000000000 })
    assert.equal(captured.config.timeout, 0); assert.notEqual(captured.config.retryOnNetworkError, true)
  })
  await test('CTX-01 / UI-08: files cannot be copied out of a library by menu or Ctrl-drag, moving still works', async () => {
    const { itemDropEffect, setItemDragData, clearItemDragState } = await server.ssrLoadModule('/src/utils/dragItems.ts')
    const { transferItems, NO_COPY_MESSAGE } = await server.ssrLoadModule('/src/utils/itemTransfer.ts')
    const previous = { copy: fileApi.copy, move: fileApi.move, warning: ElMessage.warning, success: ElMessage.success, document: globalThis.document }
    const calls = [], warnings = []
    fileApi.copy = async (ids, target) => { calls.push(['copy', ids, target]); return { files: ids } }
    fileApi.move = async (ids, target) => { calls.push(['move', ids, target]); return { files: ids } }
    ElMessage.warning = message => warnings.push(message); ElMessage.success = () => {}
    globalThis.document = { createElement: () => ({ style: {}, appendChild() {}, remove() {} }), body: { appendChild() {} } }
    const start = state => setItemDragData({ dataTransfer: { setData() {}, setDragImage() {} } }, state)
    try {
      // 工作区里拖出的文件：按住 Ctrl 复制，否则移动
      start({ kind: 'file', fileIds: [1] })
      assert.equal(itemDropEffect({ ctrlKey: true }), 'copy'); assert.equal(itemDropEffect({ metaKey: true }), 'copy')
      assert.equal(itemDropEffect({}), 'move')
      // 媒体库里拖出的文件：按住 Ctrl 时落点拒收，不按照常移动
      const fromLibrary = { kind: 'file', fileIds: [1, 2], noCopy: true }
      start(fromLibrary)
      assert.equal(itemDropEffect({ ctrlKey: true }), 'none'); assert.equal(itemDropEffect({ metaKey: true }), 'none')
      assert.equal(itemDropEffect({}), 'move')
      // 落点兜底：要求复制时不调接口，提示原因
      assert.equal(await transferItems(fromLibrary, { targetPath: 'D:/ws/in', targetWs: 'D:/ws', copy: true }), false)
      assert.deepEqual(calls, []); assert.deepEqual(warnings, [NO_COPY_MESSAGE])
      assert.equal(await transferItems(fromLibrary, { targetPath: 'D:/ws/in', targetWs: 'D:/ws', copy: false }), true)
      assert.equal(await transferItems({ kind: 'file', fileIds: [3] }, { targetPath: 'D:/ws/in', targetWs: 'D:/ws', copy: true }), true)
      assert.deepEqual(calls, [['move', [1, 2], 'D:/ws/in'], ['copy', [3], 'D:/ws/in']])
    } finally {
      clearItemDragState(); globalThis.document = previous.document
      fileApi.copy = previous.copy; fileApi.move = previous.move
      ElMessage.warning = previous.warning; ElMessage.success = previous.success
    }
    assert.equal(itemDropEffect({ ctrlKey: true }), 'copy')

    const { readFile } = await import('node:fs/promises')
    const source = path => readFile(new URL(`../src/${path}`, import.meta.url), 'utf8')
    const view = await source('views/BrowserView.vue')
    // 右键菜单的“移动到…”“复制到…”在媒体库视角下不显示（CTX-01，见下方专门的用例）
    assert.match(view, /<template v-if="!inLibraryView">\s*<div class="context-menu-item" @click="openMoveDialog\(\)">/)
    assert.match(view.match(/async function openCopyDialog\(\) \{([\s\S]*?)\n\}/)[1], /if \(inLibraryView\.value\) return/)
    assert.match(view.match(/function handleFileDragStart\([^)]*\) \{([\s\S]*?)\n\}/)[1], /noCopy: inLibraryView\.value/)
    // 每个落点都用同一个判定，不各写一份 Ctrl 判断
    const targets = ['views/BrowserView.vue', 'views/MainLayout.vue', 'components/BrowserTabsBar.vue', 'components/FolderCard.vue',
      'components/FolderTreeNode.vue', 'components/FolderTreePanel.vue', 'components/HoneycombTree.vue']
    for (const path of targets) {
      const text = await source(path)
      assert.match(text, /dropEffect = itemDropEffect\(event\)/, path)
      assert.doesNotMatch(text, /dropEffect = event\.ctrlKey/, path)
    }
    assert.match((await source('views/MainLayout.vue')).match(/async function onWorkspaceDrop\([^)]*\) \{([\s\S]*?)\n\}/)[1], /if \(copy && drag\.noCopy\)/)
  })
  await test('UI-08-10 / DLG-08: pasted disk files are copied by path, cut items are moved one by one', async () => {
    const { useExternalImport } = await server.ssrLoadModule('/src/composables/useExternalImport.ts')
    const { planToDroppedItems, pastedFileItems, droppedFileName, droppedFileSize, isDiskFile } = await server.ssrLoadModule('/src/utils/externalDrop.ts')
    const previous = { folders: fileApi.createUploadFolders, upload: fileApi.uploadFile, copy: fileApi.copyFromDisk, move: fileApi.moveFromDisk }
    const plan = {
      items: [
        { source: 'E:/src/相册', name: '相册', kind: 'folder', file_id: null, workspace: null },
        { source: 'E:/src/a.jpg', name: 'a.jpg', kind: 'file', file_id: 5, workspace: 'D:/other' },
      ],
      folders: ['相册', '相册/2024'],
      files: [
        { source: 'E:/src/a.jpg', dir: '', name: 'a.jpg', size: 10, modified_ms: 1 },
        { source: 'E:/src/相册/2024/b.jpg', dir: '相册/2024', name: 'b.jpg', size: 30, modified_ms: 2 },
      ],
      unreadable: 1, missing: [],
    }
    const items = planToDroppedItems(plan)
    assert.deepEqual(items.entries, plan.items); assert.deepEqual(items.folders, plan.folders); assert.equal(items.unreadable, 1)
    assert.equal(isDiskFile(items.files[1]), true); assert.equal(droppedFileName(items.files[1]), 'b.jpg'); assert.equal(droppedFileSize(items.files[1]), 30)
    // 浏览器兜底：粘贴事件里只有文件
    const pasted = pastedFileItems({ files: [{ name: 'p.png', size: 2 }] })
    assert.deepEqual(pasted.files.map(entry => [entry.dir, droppedFileName(entry), isDiskFile(entry)]), [['', 'p.png', false]])
    assert.equal(pastedFileItems({ files: [] }), null); assert.equal(pastedFileItems(null), null)
    try {
      // 复制：目录先建好（顶层改名同样适用），文件按路径交给后端复制，带取消信号；不走上传
      const copies = []
      fileApi.createUploadFolders = async () => ({ roots: { 相册: '相册 (1)' } })
      fileApi.uploadFile = async () => { throw new Error('pasted files must not be uploaded') }
      fileApi.copyFromDisk = async (root, target, source, options) => { copies.push([root, target, source, options.signal instanceof AbortSignal]); return {} }
      let state = useExternalImport()
      let outcome = await state.run(items, 'D:/ws', 'D:/ws/in')
      assert.deepEqual(copies.sort(), [
        ['D:/ws', 'D:/ws/in', 'E:/src/a.jpg', true], ['D:/ws', 'D:/ws/in/相册 (1)/2024', 'E:/src/相册/2024/b.jpg', true],
      ])
      assert.deepEqual(outcome, { copied: 2, failures: [], cancelled: false, stopped: '' })
      assert.deepEqual({ ...state.progress }, { total: 2, done: 2, bytesTotal: 40, bytesDone: 40 })
      assert.equal(state.mode.value, 'copy')
      // 来源读不了（400）只算这一个失败，不整批停止
      fileApi.copyFromDisk = async (root, target, source) => {
        if (source.endsWith('b.jpg')) throw { response: { status: 400, data: { detail: '来源不存在' } } }
        return {}
      }
      state = useExternalImport()
      outcome = await state.run(items, 'D:/ws', 'D:/ws')
      assert.equal(outcome.copied, 1); assert.equal(outcome.stopped, '')
      assert.deepEqual(outcome.failures, [{ name: '相册/2024/b.jpg', reason: '来源不存在' }])
      assert.equal(state.progress.bytesDone, 10)

      // 剪切：逐个顶层项目移动，进度按顶层项目计；已在目标目录的计为跳过
      const moves = []
      fileApi.moveFromDisk = async (root, target, source) => {
        moves.push([root, target, source])
        return { moved_files: 1, target_path: source, skipped: source.endsWith('a.jpg') }
      }
      state = useExternalImport()
      const moving = state.runMove(items.entries, 'D:/ws', 'D:/ws/in')
      assert.equal(state.mode.value, 'move'); assert.equal(state.running.value, true)
      outcome = await moving
      assert.deepEqual(moves, [['D:/ws', 'D:/ws/in', 'E:/src/相册'], ['D:/ws', 'D:/ws/in', 'E:/src/a.jpg']])
      assert.deepEqual(outcome, { moved: 1, skipped: 1, failures: [], cancelled: false, stopped: '' })
      assert.deepEqual([state.progress.total, state.progress.done], [2, 2]); assert.equal(state.running.value, false)

      // 顺序执行：同一时间只移动一项，取消在两项之间生效
      const gates = []
      fileApi.moveFromDisk = () => new Promise(resolve => gates.push(resolve))
      state = useExternalImport()
      const three = [...items.entries, { source: 'E:/src/c.jpg', name: 'c.jpg', kind: 'file', file_id: null, workspace: null }]
      const pending = state.runMove(three, 'D:/ws', 'D:/ws')
      await new Promise(resolve => setTimeout(resolve, 0))
      assert.equal(gates.length, 1)
      state.cancel(); gates[0]({ moved_files: 3, target_path: 'x', skipped: false })
      outcome = await pending
      assert.equal(outcome.moved, 1); assert.equal(outcome.cancelled, true); assert.equal(gates.length, 1)

      // 目标目录没了（404）：不再继续；单项失败（400）继续下一项
      let attempts = 0
      fileApi.moveFromDisk = async () => { attempts += 1; throw { response: { status: 404, data: { detail: '目标目录不存在' } } } }
      outcome = await useExternalImport().runMove(three, 'D:/ws', 'D:/ws')
      assert.equal(outcome.stopped, '目标目录不存在'); assert.equal(attempts, 1); assert.equal(outcome.cancelled, false)
      fileApi.moveFromDisk = async (root, target, source) => {
        if (source.endsWith('相册')) throw { response: { status: 400, data: { detail: '不能移进自身' } } }
        return { moved_files: 1, target_path: source, skipped: false }
      }
      outcome = await useExternalImport().runMove(three, 'D:/ws', 'D:/ws')
      assert.equal(outcome.moved, 2); assert.deepEqual(outcome.failures, [{ name: '相册', reason: '不能移进自身' }])
    } finally {
      Object.assign(fileApi, { createUploadFolders: previous.folders, uploadFile: previous.upload, copyFromDisk: previous.copy, moveFromDisk: previous.move })
    }
  })
  await test('DLG-08 / UI-08-18: drops prompt for a folder only in all-files mode, other modes copy into the current folder', async () => {
    const store = useFileStore(), app = useAppStore()
    app.workspaces = ['D:/ws']; app.activeWorkspace = 'D:/ws'
    const tab = store.activeTab
    tab.workspace = 'D:/ws'; tab.browseMode = 'explorer'; tab.currentFolderPath = 'D:/ws/相册'; tab.loaded = true
    const previous = {
      search: fileApi.search, getContents: folderApi.getContents, getTree: folderApi.getTree,
      upload: fileApi.uploadFile, folders: fileApi.createUploadFolders,
    }
    fileApi.search = async () => response('new')
    folderApi.getContents = async path => ({ path, ...response('new'), dirs: [] })
    // 子目录的 file_count 已含其下各级子目录，direct_file_count 只算当前层级；root_file_count 是根目录的直接文件
    folderApi.getTree = async () => ({
      root_path: 'D:/ws', total_folders: 3, root_file_count: 3,
      folders: [
        { name: 'a', path: 'D:/ws/a', file_count: 5, direct_file_count: 1, is_expanded: false, children: [{ name: 'x', path: 'D:/ws/a/x', file_count: 4, direct_file_count: 4, is_expanded: false, children: [] }] },
        { name: '相册', path: 'D:/ws/相册', file_count: 2, direct_file_count: 2, is_expanded: false, children: [] },
      ],
    })
    const uploads = [], gates = []
    let gated = false
    fileApi.uploadFile = (root, target, file) => {
      uploads.push([root, target, file.name])
      return gated ? new Promise(resolve => gates.push(resolve)) : Promise.resolve({})
    }
    fileApi.createUploadFolders = async () => ({ roots: {} })
    await nextTick()
    const browser = fakeBrowserGlobals()
    const { state, stop } = await setupBrowserView()
    const dropped = () => ({ files: [{ file: { name: 'x.jpg', size: 4 }, dir: '' }], folders: [], unreadable: 0 })
    try {
      // 蜂巢导航、文件夹树窗、资源管理器：不弹窗，直接复制进当前目录；拖入高亮写明目标
      for (const mode of ['folder', 'tree', 'explorer']) {
        tab.browseMode = mode
        assert.equal(state.importPromptsTarget.value, false, mode)
        assert.equal(state.externalDropHint.value, '松开后复制到「相册」', mode)
      }
      tab.browseMode = 'all'
      assert.equal(state.importPromptsTarget.value, true); assert.equal(state.externalDropHint.value, '松开后选择复制到的目录')
      tab.browseMode = 'explorer'

      gated = true
      const copying = state.startImport(dropped(), 'drop')
      await new Promise(resolve => setTimeout(resolve, 0))
      assert.equal(state.showImportDialog.value, false)
      assert.deepEqual(uploads, [['D:/ws', 'D:/ws/相册', 'x.jpg']])
      // 进行中：显示进度条，不接新的拖入或粘贴
      assert.equal(state.showImportProgressBar.value, true); assert.equal(state.importMode.value, 'copy')
      assert.equal(state.externalDropBlocked.value, true)
      gates[0]({}); await copying
      assert.equal(state.showImportProgressBar.value, false); assert.equal(state.externalDropBlocked.value, false)
      gated = false

      // 全部文件模式：弹 DLG-08，根节点显示的文件数只算根目录当前层级（3），不含子目录
      tab.browseMode = 'all'; await nextTick(); await settle()
      uploads.length = 0
      await state.startImport(dropped(), 'paste')
      assert.equal(state.showImportDialog.value, true); assert.deepEqual(uploads, [])
      assert.equal(state.importDialogHeading.value, '粘贴复制的文件'); assert.equal(state.importIsMove.value, false)
      assert.equal(state.importTreeData.value[0].direct_file_count, 3)
      assert.equal(state.importTreeData.value[0].children[0].direct_file_count, 1)
      assert.equal(state.selectedImportTarget.value, 'D:/ws')
      assert.equal(state.externalDropBlocked.value, true)
      await state.confirmImportToSelectedDirectory()
      assert.equal(state.showImportDialog.value, false); assert.deepEqual(uploads, [['D:/ws', 'D:/ws', 'x.jpg']])
      // 剪切粘贴：同一个弹窗换成移动的说法，数量按顶层项目
      const cutItems = {
        files: [{ source: 'E:/a.jpg', name: 'a.jpg', size: 1, modified_ms: 1, dir: '' }, { source: 'E:/d/b.jpg', name: 'b.jpg', size: 1, modified_ms: 1, dir: 'd' }],
        folders: ['d'], unreadable: 0,
        entries: [{ source: 'E:/a.jpg', name: 'a.jpg', kind: 'file' }, { source: 'E:/d', name: 'd', kind: 'folder' }],
      }
      await state.startImport(cutItems, 'cut')
      assert.equal(state.importDialogHeading.value, '移动剪切的文件'); assert.equal(state.importIsMove.value, true)
      assert.equal(state.pendingImportSummary.value, '1 个文件 · 1 个目录')
      state.closeImportDialog()
      // 移动/复制弹窗（DLG-07）的根节点仍是整个工作区的文件数
      state.fileOpTargetWorkspace.value = 'D:/ws'
      await state.loadFileOpFolderTree()
      assert.equal(state.fileOpTreeData.value[0].file_count, 10)
    } finally {
      stop()
      Object.assign(fileApi, { search: previous.search, uploadFile: previous.upload, createUploadFolders: previous.folders })
      Object.assign(folderApi, { getContents: previous.getContents, getTree: previous.getTree })
      await browser.restore()
    }
  })
  await test('UI-08: Ctrl+V pastes files copied or cut in the system file manager into the workspace', async () => {
    const store = useFileStore(), app = useAppStore()
    app.workspaces = ['D:/ws']; app.activeWorkspace = 'D:/ws'
    const tab = store.activeTab
    tab.workspace = 'D:/ws'; tab.browseMode = 'explorer'; tab.currentFolderPath = 'D:/ws/in'; tab.loaded = true
    const previous = {
      search: fileApi.search, getContents: folderApi.getContents, getTree: folderApi.getTree, plan: fileApi.planImport, copy: fileApi.copyFromDisk,
      move: fileApi.moveFromDisk, upload: fileApi.uploadFile, folders: fileApi.createUploadFolders,
      success: ElMessage.success, warning: ElMessage.warning, info: ElMessage.info,
    }
    fileApi.search = async () => response('new')
    folderApi.getContents = async path => ({ path, ...response('new'), dirs: [] })
    folderApi.getTree = async root => ({ root_path: root, folders: [], total_folders: 0, root_file_count: 0 })
    const plan = {
      items: [{ source: 'E:/src/a.jpg', name: 'a.jpg', kind: 'file', file_id: null, workspace: null }, { source: 'E:/src/d', name: 'd', kind: 'folder', file_id: null, workspace: null }],
      folders: ['d'], files: [{ source: 'E:/src/a.jpg', dir: '', name: 'a.jpg', size: 3, modified_ms: 1 }],
      unreadable: 0, top_unreadable: 0, missing: ['E:/src/gone.txt'],
    }
    const plans = [], copies = [], moves = [], uploads = [], messages = []
    fileApi.planImport = async sources => { plans.push(sources); return plan }
    fileApi.copyFromDisk = async (root, target, source) => { copies.push([root, target, source]); return {} }
    fileApi.moveFromDisk = async (root, target, source) => { moves.push([root, target, source]); return { moved_files: 1, target_path: source, skipped: source.endsWith('d') } }
    fileApi.uploadFile = async (root, target, file) => { uploads.push([root, target, file.name]); return {} }
    fileApi.createUploadFolders = async () => ({ roots: {} })
    ElMessage.success = message => messages.push(['success', message])
    ElMessage.warning = message => messages.push(['warning', message])
    ElMessage.info = message => messages.push(['info', typeof message === 'string' ? message : message.message])
    await nextTick()
    const browser = fakeBrowserGlobals()
    const { state, stop } = await setupBrowserView()
    // Tauri 容器：invoke 走 window.__TAURI_INTERNALS__
    const invokes = [], clears = []
    let clipboard = { paths: [], cut: false, sequence: 1 }
    globalThis.window = {
      addEventListener() {}, removeEventListener() {},
      __TAURI_INTERNALS__: {
        invoke: async (cmd, args) => {
          invokes.push(cmd)
          if (cmd === 'clear_clipboard') clears.push(args)
          return cmd === 'read_clipboard_files' ? clipboard : null
        },
      },
    }
    const previousDocument = globalThis.document
    const body = { closest: () => null }
    globalThis.document = { ...previousDocument, body }
    const ctrlV = (target, extra = {}) => state.handleGlobalKeyDown(keyEvent('v', target, { ctrlKey: true, ...extra }))
    try {
      // 作用域：文件区或没有焦点（body）；输入框、弹窗里不处理；按住不放的重复不算
      assert.equal(state.isPasteTarget(body), true)
      assert.equal(state.isPasteTarget(fakeTarget('.browser-view')), true)
      assert.equal(state.isPasteTarget(fakeTarget('.detail-dock')), false)
      for (const blocker of ['input', 'textarea', '[contenteditable="true"]', '.el-dialog', '.el-overlay', '.el-popper']) {
        assert.equal(state.isPasteTarget(fakeTarget('.browser-view', blocker)), false, blocker)
      }
      ctrlV(fakeTarget('.browser-view', 'input')); ctrlV(body, { repeat: true }); ctrlV(body, { shiftKey: true })
      await settle()
      assert.deepEqual(invokes, [])
      // 媒体库视角下 Ctrl+V 另有用途：不读剪贴板，也不提示
      tab.browseMode = 'library'; ctrlV(body); tab.browseMode = 'explorer'
      await settle()
      assert.deepEqual(invokes, []); assert.deepEqual(messages, [])
      // 页面上开着任何弹窗时不处理
      globalThis.document = { ...previousDocument, body, querySelectorAll: () => [{ getClientRects: () => [{}] }] }
      ctrlV(body); await settle()
      assert.deepEqual(invokes, [])
      globalThis.document = { ...previousDocument, body, querySelectorAll: () => [{ getClientRects: () => [] }] }
      // 剪贴板里没有文件：只读一下，什么也不做
      ctrlV(body); await settle()
      assert.deepEqual(invokes, ['read_clipboard_files']); assert.deepEqual(plans, [])

      // 复制的：资源管理器模式下直接复制进当前目录；不存在的来源给出提示
      clipboard = { paths: ['E:/src/a.jpg', 'E:/src/d', 'E:/src/gone.txt'], cut: false, sequence: 5 }
      invokes.length = 0
      await state.pasteClipboardFiles()
      assert.deepEqual(plans, [clipboard.paths])
      assert.deepEqual(copies, [['D:/ws', 'D:/ws/in', 'E:/src/a.jpg']]); assert.deepEqual(moves, [])
      assert.equal(state.showImportDialog.value, false)
      assert.ok(messages.some(([kind, text]) => kind === 'warning' && text.includes('不存在') && text.includes('gone.txt')), JSON.stringify(messages))
      assert.ok(messages.some(([kind, text]) => kind === 'success' && text === '已复制 1 个文件'), JSON.stringify(messages))
      assert.deepEqual(invokes, ['read_clipboard_files'])

      // 剪切的：逐个顶层项目移动，全部成功后清空剪贴板；已在目标目录的写进提示。
      // 清空时带上读剪贴板时的序列号：期间剪贴板换过内容时 Rust 端不清空
      clipboard = { paths: ['E:/src/a.jpg', 'E:/src/d'], cut: true, sequence: 42 }
      invokes.length = 0; messages.length = 0; copies.length = 0
      await state.pasteClipboardFiles()
      assert.deepEqual(moves, [['D:/ws', 'D:/ws/in', 'E:/src/a.jpg'], ['D:/ws', 'D:/ws/in', 'E:/src/d']]); assert.deepEqual(copies, [])
      assert.deepEqual(invokes, ['read_clipboard_files', 'clear_clipboard']); assert.deepEqual(clears, [{ sequence: 42 }])
      assert.ok(messages.some(([kind, text]) => kind === 'success' && text === '已移动 1 项，1 项已在目标目录，未移动'), JSON.stringify(messages))
      // 目录内部读不了的随目录移走，不报成读取失败；只有顶层来源本身读不了的才提示「未移动」，并且不清空剪贴板
      plan.unreadable = 4; plan.top_unreadable = 0
      invokes.length = 0; messages.length = 0; moves.length = 0; clears.length = 0
      await state.pasteClipboardFiles()
      assert.deepEqual(clears, [{ sequence: 42 }])
      assert.ok(messages.every(([, text]) => !text.includes('读取失败')), JSON.stringify(messages))
      plan.unreadable = 5; plan.top_unreadable = 1
      invokes.length = 0; messages.length = 0; moves.length = 0; clears.length = 0
      await state.pasteClipboardFiles()
      assert.equal(moves.length, 2); assert.deepEqual(clears, [])
      assert.ok(messages.some(([kind, text]) => kind === 'warning' && text === '已移动 1 项，1 项已在目标目录，未移动，1 项读取失败，未移动'), JSON.stringify(messages))
      // 粘贴的项目本身都读不了：提示，不是什么也没发生
      const savedItems = plan.items
      plan.items = []; plan.unreadable = 2; plan.top_unreadable = 2
      messages.length = 0; moves.length = 0
      await state.pasteClipboardFiles()
      assert.deepEqual(moves, []); assert.ok(messages.some(([kind, text]) => kind === 'warning' && text === '2 项读取失败'), JSON.stringify(messages))
      plan.items = savedItems; plan.unreadable = 0; plan.top_unreadable = 0
      // 读剪贴板时没有序列号（旧版本 Rust 端）：不清空
      clipboard = { paths: ['E:/src/a.jpg', 'E:/src/d'], cut: true }
      invokes.length = 0; clears.length = 0
      await state.pasteClipboardFiles()
      assert.deepEqual(invokes, ['read_clipboard_files'])
      clipboard = { paths: ['E:/src/a.jpg', 'E:/src/d'], cut: true, sequence: 42 }
      // 有失败时不清空剪贴板
      fileApi.moveFromDisk = async () => { throw { response: { status: 400, data: { detail: '来源不存在' } } } }
      invokes.length = 0
      await state.pasteClipboardFiles()
      assert.deepEqual(invokes, ['read_clipboard_files'])
      fileApi.moveFromDisk = async (root, target, source) => { moves.push([root, target, source]); return { moved_files: 1, target_path: source, skipped: false } }

      // 全部文件模式：打开 DLG-08 选目录，剪切时是移动的说法
      tab.browseMode = 'all'; await nextTick(); await settle()
      moves.length = 0; clears.length = 0
      clipboard = { paths: ['E:/src/a.jpg', 'E:/src/d'], cut: true, sequence: 77 }
      await state.pasteClipboardFiles()
      assert.equal(state.showImportDialog.value, true); assert.equal(state.importIsMove.value, true); assert.deepEqual(moves, [])
      // 弹窗开着时不再接新的粘贴
      invokes.length = 0
      ctrlV(body); await settle()
      assert.deepEqual(invokes, [])
      await state.confirmImportToSelectedDirectory()
      assert.deepEqual(moves, [['D:/ws', 'D:/ws', 'E:/src/a.jpg'], ['D:/ws', 'D:/ws', 'E:/src/d']])
      assert.equal(state.showImportDialog.value, false)
      // 序列号随等待选目录的内容一起带到移动完成
      assert.deepEqual(clears, [{ sequence: 77 }])

      // 浏览器开发模式兜底：paste 事件里的文件当作拖入的文件上传（Tauri 里不挂这个监听）
      let prevented = false
      clipboard = { paths: [], cut: false }
      state.handleWindowPaste({ target: body, defaultPrevented: false, clipboardData: { files: [{ name: 'p.png', size: 2 }] }, preventDefault() { prevented = true } })
      await settle()
      assert.equal(prevented, true); assert.equal(state.showImportDialog.value, true)
      assert.equal(state.importDialogHeading.value, '粘贴复制的文件')
      state.closeImportDialog()
      // 没有文件时不拦（文字粘贴照常）
      prevented = false
      state.handleWindowPaste({ target: body, defaultPrevented: false, clipboardData: { files: [] }, preventDefault() { prevented = true } })
      assert.equal(prevented, false)

      // 全局视图（没有当前工作区）：剪贴板有文件时提示先进入工作区
      clipboard = { paths: ['E:/src/a.jpg'], cut: false, sequence: 3 }
      messages.length = 0; plans.length = 0
      app.isGlobalView = true
      await state.pasteClipboardFiles()
      assert.deepEqual(plans, []); assert.ok(messages.some(([kind, text]) => kind === 'warning' && text === '先进入一个工作区再粘贴'), JSON.stringify(messages))
    } finally {
      stop()
      globalThis.document = previousDocument
      app.isGlobalView = false
      Object.assign(fileApi, {
        search: previous.search, planImport: previous.plan, copyFromDisk: previous.copy, moveFromDisk: previous.move,
        uploadFile: previous.upload, createUploadFolders: previous.folders,
      })
      folderApi.getContents = previous.getContents; folderApi.getTree = previous.getTree
      ElMessage.success = previous.success; ElMessage.warning = previous.warning; ElMessage.info = previous.info
      await browser.restore()
    }
  })
  await test('UI-08: drops and pastes hold the import while reading, re-check afterwards, and the global view imports into the current folder', async () => {
    const store = useFileStore(), app = useAppStore()
    app.workspaces = ['D:/ws', 'D:/other']; app.activeWorkspace = 'D:/ws'
    const tab = store.activeTab
    tab.workspace = 'D:/ws'; tab.browseMode = 'explorer'; tab.currentFolderPath = 'D:/ws/in'; tab.loaded = true
    const previous = {
      search: fileApi.search, getContents: folderApi.getContents, getTree: folderApi.getTree, plan: fileApi.planImport,
      copy: fileApi.copyFromDisk, upload: fileApi.uploadFile, folders: fileApi.createUploadFolders,
      success: ElMessage.success, warning: ElMessage.warning, info: ElMessage.info,
    }
    fileApi.search = async () => response('new')
    folderApi.getContents = async path => ({ path, ...response('new'), dirs: [] })
    folderApi.getTree = async root => ({ root_path: root, folders: [], total_folders: 0, root_file_count: 0 })
    const plans = [], copies = [], uploads = [], messages = [], uploadGates = []
    let gateUploads = false
    fileApi.planImport = async sources => {
      plans.push(sources)
      return {
        items: [{ source: 'E:/src/a.jpg', name: 'a.jpg', kind: 'file', file_id: null, workspace: null }],
        folders: [], files: [{ source: 'E:/src/a.jpg', dir: '', name: 'a.jpg', size: 3, modified_ms: 1 }],
        unreadable: 0, top_unreadable: 0, missing: [],
      }
    }
    fileApi.copyFromDisk = async (root, target, source) => { copies.push([root, target, source]); return {} }
    fileApi.uploadFile = (root, target, file) => {
      uploads.push([root, target, file.name])
      return gateUploads ? new Promise(resolve => uploadGates.push(resolve)) : Promise.resolve({})
    }
    fileApi.createUploadFolders = async () => ({ roots: {} })
    ElMessage.success = message => messages.push(['success', message])
    ElMessage.warning = message => messages.push(['warning', message])
    ElMessage.info = message => { messages.push(['info', typeof message === 'string' ? message : message.message]); return { close() {} } }
    await nextTick()
    const browser = fakeBrowserGlobals()
    const { state, stop } = await setupBrowserView()
    // 拖入：顶层条目同步取出，文件内容按 gate 放行，模拟大目录读取要一会儿
    const readGates = []
    const dropEvent = (name = 'x.jpg') => {
      const counter = { reads: 0 }
      const entry = { isFile: true, name, file: resolve => readGates.push(() => resolve({ name, size: 4 })) }
      const event = {
        dataTransfer: {
          types: ['Files'], dropEffect: '',
          get items() { counter.reads += 1; return [{ kind: 'file', webkitGetAsEntry: () => entry }] },
        },
        preventDefault() {}, stopPropagation() {},
      }
      return { event, counter }
    }
    const clipGates = []
    globalThis.window = {
      addEventListener() {}, removeEventListener() {},
      __TAURI_INTERNALS__: {
        invoke: async cmd => cmd === 'read_clipboard_files' ? new Promise(resolve => clipGates.push(resolve)) : null,
      },
    }
    const previousDocument = globalThis.document
    const body = { closest: () => null }
    globalThis.document = { ...previousDocument, body, querySelectorAll: () => [] }
    try {
      // 1. 拖入读取期间占住：不接新的拖入与粘贴
      const first = dropEvent('x.jpg')
      const dropping = state.handleExternalDrop(first.event)
      assert.equal(first.counter.reads, 1, 'entries are taken synchronously')
      assert.equal(state.dropReading.value, true); assert.equal(state.externalDropBlocked.value, true)
      const second = dropEvent('y.jpg')
      await state.handleExternalDrop(second.event)
      assert.equal(second.counter.reads, 0, 'a second drop is refused while reading')
      const over = dropEvent('y.jpg').event
      state.handleExternalDragOver(over)
      assert.equal(over.dataTransfer.dropEffect, 'none')
      await state.pasteClipboardFiles()
      assert.equal(clipGates.length, 0, 'paste is refused while a drop is being read')
      // 读完正常导入，进入 startImport 之前已复位
      readGates.shift()(); await dropping
      assert.equal(state.dropReading.value, false)
      assert.deepEqual(uploads, [['D:/ws', 'D:/ws/in', 'x.jpg']])

      // 读完复查：读取期间打开了重命名、移动复制等弹窗（或切去了媒体库、另一次导入已经开始），都放弃这次拖入
      uploads.length = 0
      let pending = state.handleExternalDrop(dropEvent('z.jpg').event)
      state.showRenameDialog.value = true
      readGates.shift()(); await pending
      assert.equal(state.dropReading.value, false); assert.deepEqual(uploads, [])
      state.showRenameDialog.value = false
      pending = state.handleExternalDrop(dropEvent('z.jpg').event)
      state.showFileOpDialog.value = true
      readGates.shift()(); await pending
      assert.deepEqual(uploads, [])
      state.showFileOpDialog.value = false
      uploads.length = 0

      // 正在复制时：拖入不接，promptImportTarget / executeImport 兜底也不换掉进行中的任务
      gateUploads = true
      const running = state.startImport({ files: [{ file: { name: 'r.jpg', size: 1 }, dir: '' }], folders: [], unreadable: 0 }, 'drop')
      await new Promise(resolve => setTimeout(resolve, 0))
      assert.equal(state.importRunning.value, true)
      const during = dropEvent('w.jpg')
      await state.handleExternalDrop(during.event)
      assert.equal(during.counter.reads, 0)
      const extra = { files: [{ file: { name: 'e.jpg', size: 1 }, dir: '' }], folders: [], unreadable: 0 }
      await state.promptImportTarget(extra, 'drop')
      assert.equal(state.showImportDialog.value, false)
      await state.executeImport(extra, 'drop', 'D:/ws', 'D:/ws')
      assert.deepEqual(uploads, [['D:/ws', 'D:/ws/in', 'r.jpg']])
      uploadGates.shift()({}); await running
      gateUploads = false; uploads.length = 0

      // 粘贴读剪贴板期间同样占住：拖入不接；读完后复查，弹窗开着就放弃
      const pasting = state.pasteClipboardFiles()
      assert.equal(state.pasteReading.value, true); assert.equal(state.externalDropBlocked.value, true)
      const whilePasting = dropEvent('p.jpg')
      await state.handleExternalDrop(whilePasting.event)
      assert.equal(whilePasting.counter.reads, 0)
      state.showRenameDialog.value = true
      clipGates.shift()({ paths: ['E:/src/a.jpg'], cut: false, sequence: 1 }); await pasting
      assert.equal(state.pasteReading.value, false); assert.deepEqual(copies, [])
      state.showRenameDialog.value = false

      // 2. 全局视图：资源管理器停在某个工作区里的目录时，拖入、粘贴复制进这个目录，工作区由目录推出
      app.isGlobalView = true
      await nextTick(); await settle()
      const globalTab = store.activeTab
      globalTab.browseMode = 'explorer'; globalTab.currentFolderPath = 'D:/other/相册'
      await nextTick(); await settle()
      assert.equal(app.currentWorkspace, null)
      assert.equal(state.importWorkspace.value, 'D:/other')
      assert.equal(state.externalDropHint.value, '松开后复制到「相册」'); assert.equal(state.externalDropTargetMissing.value, false)
      const okOver = dropEvent().event
      state.handleExternalDragOver(okOver)
      assert.equal(okOver.dataTransfer.dropEffect, 'copy')
      messages.length = 0
      const globalDrop = state.handleExternalDrop(dropEvent('g.jpg').event)
      readGates.shift()(); await globalDrop
      assert.deepEqual(uploads, [['D:/other', 'D:/other/相册', 'g.jpg']])
      const globalPaste = state.pasteClipboardFiles()
      await new Promise(resolve => setTimeout(resolve, 0))
      clipGates.shift()({ paths: ['E:/src/a.jpg'], cut: false, sequence: 2 }); await globalPaste
      assert.deepEqual(copies, [['D:/other', 'D:/other/相册', 'E:/src/a.jpg']])
      // 停在根层级（列出各工作区）：推不出目标。高亮写明原因并拒收，不出现空的「」
      globalTab.currentFolderPath = ''
      assert.equal(state.importWorkspace.value, null)
      assert.equal(state.externalDropHint.value, '先进入一个目录再拖入'); assert.equal(state.externalDropTargetMissing.value, true)
      const refusedOver = dropEvent().event
      state.handleExternalDragOver(refusedOver)
      assert.equal(refusedOver.dataTransfer.dropEffect, 'none'); assert.equal(state.externalDropActive.value, true)
      messages.length = 0; uploads.length = 0; plans.length = 0
      await state.startImport({ files: [{ file: { name: 'n.jpg', size: 1 }, dir: '' }], folders: [], unreadable: 0 }, 'drop')
      assert.deepEqual(uploads, []); assert.ok(messages.some(([kind, text]) => kind === 'warning' && text === '先进入一个目录再拖入'), JSON.stringify(messages))
      messages.length = 0
      const rootPaste = state.pasteClipboardFiles()
      await new Promise(resolve => setTimeout(resolve, 0))
      clipGates.shift()({ paths: ['E:/src/a.jpg'], cut: false, sequence: 3 }); await rootPaste
      assert.deepEqual(plans, []); assert.ok(messages.some(([kind, text]) => kind === 'warning' && text === '先进入一个目录再粘贴'), JSON.stringify(messages))
      // 全部文件模式下仍要先进入工作区（要在工作区里选目录）
      globalTab.browseMode = 'all'
      assert.equal(state.importWorkspace.value, null); assert.equal(state.externalDropHint.value, '松开后选择复制到的目录')
      messages.length = 0
      await state.startImport({ files: [{ file: { name: 'n.jpg', size: 1 }, dir: '' }], folders: [], unreadable: 0 }, 'drop')
      assert.ok(messages.some(([kind, text]) => kind === 'warning' && text === '先进入一个工作区再拖入文件'), JSON.stringify(messages))
    } finally {
      stop()
      globalThis.document = previousDocument
      app.isGlobalView = false
      Object.assign(fileApi, {
        search: previous.search, planImport: previous.plan, copyFromDisk: previous.copy,
        uploadFile: previous.upload, createUploadFolders: previous.folders,
      })
      folderApi.getContents = previous.getContents; folderApi.getTree = previous.getTree
      ElMessage.success = previous.success; ElMessage.warning = previous.warning; ElMessage.info = previous.info
      await browser.restore()
    }
  })
  await test('UI-08-10: copy cancellation discards the file on both paths and a 499 from the backend is not a failure', async () => {
    const { useExternalImport } = await server.ssrLoadModule('/src/composables/useExternalImport.ts')
    const { planToDroppedItems } = await server.ssrLoadModule('/src/utils/externalDrop.ts')
    const previous = { copy: fileApi.copyFromDisk, folders: fileApi.createUploadFolders }
    // 顶层跳过数随粘贴内容带着走，旧后端没有这个字段时按 0
    const base = { items: [], folders: [], files: [], unreadable: 3, missing: [] }
    assert.equal(planToDroppedItems({ ...base, top_unreadable: 1 }).topUnreadable, 1)
    assert.equal(planToDroppedItems(base).topUnreadable, 0)
    const files = Array.from({ length: 6 }, (_, index) => ({ source: `E:/${index}.bin`, name: `${index}.bin`, size: 1, modified_ms: 1, dir: '' }))
    const items = { files, folders: [], unreadable: 0 }
    try {
      fileApi.createUploadFolders = async () => ({ roots: {} })
      // 粘贴复制：取消时断开请求（带 signal），被断开的不算失败
      const gates = []
      fileApi.copyFromDisk = (root, target, source, options) => new Promise((resolve, reject) => {
        gates.push(resolve)
        options.signal.addEventListener('abort', () => reject({ code: 'ERR_CANCELED' }))
      })
      let state = useExternalImport()
      let pending = state.run(items, 'D:/ws', 'D:/ws')
      await new Promise(resolve => setTimeout(resolve, 0))
      gates[0]({}); await new Promise(resolve => setTimeout(resolve, 0))
      state.cancel()
      let outcome = await pending
      assert.equal(outcome.cancelled, true); assert.equal(outcome.copied, 1); assert.deepEqual(outcome.failures, [])
      // 后端已察觉断开、先回了 499：同样按取消处理，不计入失败，后面的不再开始
      let calls = 0
      fileApi.copyFromDisk = async () => { calls += 1; throw { response: { status: 499, data: { detail: '已取消' } } } }
      state = useExternalImport()
      outcome = await state.run(items, 'D:/ws', 'D:/ws')
      assert.equal(outcome.cancelled, true); assert.deepEqual(outcome.failures, []); assert.equal(outcome.stopped, '')
      assert.ok(calls <= 3, `stopped after ${calls} attempts`)
    } finally { fileApi.copyFromDisk = previous.copy; fileApi.createUploadFolders = previous.folders }
    // 接口注释与取消说明对两条路径都成立
    const { readFile } = await import('node:fs/promises')
    const composable = await readFile(new URL('../src/composables/useExternalImport.ts', import.meta.url), 'utf8')
    assert.match(composable, /拖入的上传与粘贴的按路径复制都由后端在连接断开后停下/)
  })
  await test('CTX-01 / UI-08-10 / UI-08-18: library menus drop move and copy, drop hint and progress bar follow the browse mode', async () => {
    const { readFile } = await import('node:fs/promises')
    const source = path => readFile(new URL(`../src/${path}`, import.meta.url), 'utf8')
    const view = await source('views/BrowserView.vue')
    // 媒体库视角下“移动到…”“复制到…”整个不显示，不是置灰
    const menu = view.slice(view.indexOf(':virtual-ref="fileContextMenuTrigger"'), view.indexOf('</el-popover>', view.indexOf(':virtual-ref="fileContextMenuTrigger"')))
    const group = menu.match(/<template v-if="!inLibraryView">([\s\S]*?)<\/template>/)[1]
    assert.match(group, /<span>移动到\.\.\.<\/span>/); assert.match(group, /<span>复制到\.\.\.<\/span>/)
    assert.match(group, /@click="openCopyDialog\(\)"/)
    assert.doesNotMatch(view, /NO_COPY_MESSAGE/); assert.doesNotMatch(menu, /disabled: inLibraryView/)
    // 拖入高亮的文案跟着浏览模式变
    assert.match(view, /:data-drop-hint="externalDropHint"/)
    assert.match(view.match(/\.browser-view\.external-drop-active::after \{([^}]*)\}/)[1], /content: attr\(data-drop-hint\);/)
    // 拖入与粘贴共用一个入口
    const drop = view.match(/async function handleExternalDrop\(event: DragEvent\) \{([\s\S]*?)\n\}/)[1]
    assert.match(drop, /await startImport\(items, 'drop'\)/)
    assert.match(view, /source = clip\.cut \? 'cut' : 'paste'/)
    assert.match(view.match(/async function pasteClipboardFiles\(\) \{([\s\S]*?)\n\}/)[1], /await startImport\(items, source\)/)
    // 浏览器兜底只在非 Tauri 环境挂上
    assert.match(view, /if \(!isTauriEnv\(\)\) window\.addEventListener\('paste', handleWindowPaste\)/)
    // UI-08-18 进度条：写明正在复制/移动与取消按钮
    assert.match(view, /<ImportProgressBar\s+v-if="showImportProgressBar"/)
    const bar = await source('components/ImportProgressBar.vue')
    assert.match(bar, /class="import-progress-bar"/)
    assert.match(bar, /`正在\$\{props\.mode === 'move' \? '移动' : '复制'\} \$\{props\.done\} \/ \$\{props\.total\}`/)
    assert.match(bar, />取消<\/el-button>/)
    // 接口路径按约定
    const api = await source('api/files.ts')
    for (const path of ['/api/files/import/plan', '/api/files/import/copy', '/api/files/import/move']) assert.ok(api.includes(`'${path}'`), path)
  })
  await test('CTX-01: "show in workspace" opens a workspace tab at the file folder and selects it', async () => {
    // 菜单项只在媒体库视角出现，单选时可用，放在「在资源管理器中显示」之后
    const { readFile } = await import('node:fs/promises')
    const view = await readFile(new URL('../src/views/BrowserView.vue', import.meta.url), 'utf8')
    const start = view.indexOf(':virtual-ref="fileContextMenuTrigger"')
    const menu = view.slice(start, view.indexOf('</el-popover>', start))
    const item = menu.match(/<div\s+v-if="inLibraryView"([\s\S]*?)<\/div>/)
    assert.ok(item, 'menu item guarded by inLibraryView')
    assert.match(item[1], /:class="\{ disabled: contextMenuTargetIds\.length !== 1 \}"/)
    assert.match(item[1], /@click="contextMenuTargetIds\.length === 1 && showInWorkspace\(\)"/)
    assert.match(item[1], /<span>在工作区中显示<\/span>/)
    assert.ok(menu.indexOf('在资源管理器中显示') < menu.indexOf('在工作区中显示'))
    assert.doesNotMatch(menu.match(/<template v-if="!inLibraryView">([\s\S]*?)<\/template>/)[1], /在工作区中显示/)

    const store = useFileStore(), app = useAppStore()
    app.workspaces = ['D:\\Media', 'D:\\Media\\Movies', 'E:/Other']; app.activeWorkspace = 'E:/Other'
    const origin = store.activeTab
    Object.assign(origin, { workspace: 'E:/Other', browseMode: 'library', returnMode: 'all', currentFolderPath: 'E:/Other' })
    origin.library = { libraryId: 3, facetId: null, valueId: null, conds: [], unsorted: false }
    const previous = folderApi.getContents
    const calls = []
    // 目录分两页：目标文件在第二页
    let pages = { first: [{ id: 1, name: 'x.mp4', path: 'd:/media/movies/sub/x.mp4', tag_ids: [] }], second: [{ id: 9, name: 'a.mp4', path: 'd:/media/movies/sub/a.mp4', tag_ids: [] }] }
    folderApi.getContents = async (path, offset) => {
      calls.push([path, offset])
      return offset ? { files: pages.second, total: 2, has_more: false, dirs: [] } : { files: pages.first, total: 2, has_more: true, dirs: [] }
    }
    try {
      // 最长匹配、不分大小写与分隔符；进媒体库前是全部文件时用资源管理器；第一页没有就往后翻
      const shown = await store.revealFileInWorkspace({ id: 9, name: 'a.mp4', path: 'd:/media/movies/sub/a.mp4', tag_ids: [] })
      assert.equal(shown.status, 'shown'); assert.equal(shown.index, 1)
      assert.equal(store.activeTabId, shown.tabId); assert.notEqual(shown.tabId, origin.id)
      const tab = store.tabs.get(shown.tabId)
      assert.equal(tab.workspace, 'D:\\Media\\Movies'); assert.equal(tab.isGlobalView, false)
      assert.equal(tab.browseMode, 'explorer'); assert.equal(tab.currentFolderPath, 'd:/media/movies/sub')
      assert.equal(tab.folderByWorkspace['D:\\Media\\Movies'], 'd:/media/movies/sub')
      assert.deepEqual(calls, [['d:/media/movies/sub', 0], ['d:/media/movies/sub', 1]])
      assert.deepEqual([...tab.selectedIds], [9]); assert.equal(tab.activeId, 9)
      // appStore 跟到新标签页的工作区，原来的媒体库标签页不动
      assert.equal(app.activeWorkspace, 'D:\\Media\\Movies'); assert.equal(app.isGlobalView, false)
      assert.equal(origin.browseMode, 'library'); assert.equal(origin.workspace, 'E:/Other'); assert.equal(origin.library.libraryId, 3)

      // 进媒体库前是按目录浏览的模式（树窗）：沿用它；文件就在工作区根下时目录用工作区自己的写法
      store.activeTabId = origin.id
      origin.returnMode = 'tree'
      pages = { first: [{ id: 5, name: 'b.jpg', path: 'D:/Media/b.jpg', tag_ids: [] }], second: [] }
      const atRoot = await store.revealFileInWorkspace({ id: 5, name: 'b.jpg', path: 'D:/Media/b.jpg', tag_ids: [] })
      assert.equal(atRoot.status, 'shown')
      const rootTab = store.tabs.get(atRoot.tabId)
      assert.equal(rootTab.browseMode, 'tree'); assert.equal(rootTab.workspace, 'D:\\Media'); assert.equal(rootTab.currentFolderPath, 'D:\\Media')

      // 目录里找不到（被忽略、未入库）：标签页照开，不选中
      store.activeTabId = origin.id
      pages = { first: [{ id: 1, name: 'x.mp4', path: 'd:/media/movies/sub/x.mp4', tag_ids: [] }], second: [] }
      const missing = await store.revealFileInWorkspace({ id: 77, name: 'gone.mp4', path: 'd:/media/movies/sub/gone.mp4', tag_ids: [] })
      assert.equal(missing.status, 'missing'); assert.equal(store.tabs.get(missing.tabId).selectedIds.size, 0)

      // 不在任何工作区里：不开标签页
      store.activeTabId = origin.id
      const count = store.tabOrder.length
      assert.deepEqual(await store.revealFileInWorkspace({ id: 3, name: 'c.mp4', path: 'F:/elsewhere/c.mp4', tag_ids: [] }), { status: 'no-workspace' })
      assert.equal(store.tabOrder.length, count); assert.equal(store.activeTabId, origin.id)

      // 标签页已满：不开，交给标签栏提示
      while (store.tabOrder.length < MAX_TABS) store.tabOrder.push(`filler-${store.tabOrder.length}`)
      const hits = store.tabLimitHits
      assert.deepEqual(await store.revealFileInWorkspace({ id: 9, name: 'a.mp4', path: 'd:/media/movies/sub/a.mp4', tag_ids: [] }), { status: 'tab-limit' })
      assert.equal(store.tabLimitHits, hits + 1); assert.equal(store.activeTabId, origin.id)
    } finally {
      folderApi.getContents = previous
      store.tabOrder = store.tabOrder.filter(id => !id.startsWith('filler-'))
    }

    // 菜单处理：不在工作区里时给出提示
    const browser = fakeBrowserGlobals()
    const { state, stop } = await setupBrowserView()
    const warned = []
    ElMessage.warning = message => { warned.push(message) }
    try {
      state.contextMenuTargetFile.value = { id: 3, name: 'c.mp4', path: 'F:/elsewhere/c.mp4', tag_ids: [] }
      await state.showInWorkspace()
      assert.deepEqual(warned, ['文件不在任何工作区内'])
    } finally { ElMessage.warning = silentWarning; stop(); await browser.restore() }
  })
  await test('CTX-01: "show in workspace" waits out the honeycomb reload of the same folder before giving up', async () => {
    const store = useFileStore(), app = useAppStore()
    app.workspaces = ['D:/Media']; app.activeWorkspace = 'D:/Media'
    const origin = store.activeTab
    Object.assign(origin, { workspace: 'D:/Media', browseMode: 'library', returnMode: 'folder', currentFolderPath: 'D:/Media' })
    origin.library = { libraryId: 3, facetId: null, valueId: null, conds: [], unsorted: false }
    const previous = folderApi.getContents
    const target = { id: 9, name: 'a.mp4', path: 'D:/Media/sub/a.mp4', tag_ids: [] }
    const other = { id: 1, name: 'x.mp4', path: 'D:/Media/sub/x.mp4', tag_ids: [] }
    // 每次请求挂起，交给测试按顺序兑现
    const calls = []
    folderApi.getContents = (path, offset) => { const call = { path, offset, ...deferred() }; calls.push(call); return call.promise }
    const waitCalls = async n => { while (calls.length < n) await new Promise(resolve => setImmediate(resolve)) }
    try {
      // 情况一：蜂巢在首批请求还没回来时按同一目录重载，首批被作废，switchTab 返回时列表还是空的
      const pending = store.revealFileInWorkspace(target)
      await waitCalls(1)
      const tabId = store.activeTabId
      assert.equal(store.tabs.get(tabId).browseMode, 'folder')
      const honeycomb = store.loadFolderContents('D:/Media/sub')
      await waitCalls(2)
      calls[0].resolve({ files: [other], total: 1, has_more: false, dirs: [] })
      await new Promise(resolve => setImmediate(resolve))
      calls[1].resolve({ files: [other, target], total: 2, has_more: false, dirs: [] })
      await honeycomb
      const shown = await pending
      assert.equal(shown.status, 'shown'); assert.equal(shown.tabId, tabId); assert.equal(shown.index, 1)
      assert.deepEqual([...store.tabs.get(tabId).selectedIds], [9])

      // 情况二：目标在第二页，翻页请求在路上时蜂巢重载把它顶掉，重载落地后接着翻
      store.activeTabId = origin.id
      calls.length = 0
      const paging = store.revealFileInWorkspace(target)
      await waitCalls(1)
      const pageTab = store.tabs.get(store.activeTabId)
      calls[0].resolve({ files: [other], total: 2, has_more: true, dirs: [] })
      await waitCalls(2)
      assert.equal(calls[1].offset, 1)
      const reload = store.loadFolderContents('D:/Media/sub')
      await waitCalls(3)
      calls[1].resolve({ files: [target], total: 2, has_more: false, dirs: [] })
      await new Promise(resolve => setImmediate(resolve))
      calls[2].resolve({ files: [other], total: 2, has_more: true, dirs: [] })
      await reload
      await waitCalls(4)
      assert.equal(calls[3].offset, 1)
      calls[3].resolve({ files: [target], total: 2, has_more: false, dirs: [] })
      const second = await paging
      assert.equal(second.status, 'shown'); assert.equal(second.index, 1)
      assert.deepEqual(pageTab.files.map(item => item.id), [1, 9]); assert.deepEqual([...pageTab.selectedIds], [9])
    } finally { folderApi.getContents = previous }
  })
  await test('CTX-01: scrolling to the shown file runs after the tab switch restores its scroll position', async () => {
    const browser = fakeBrowserGlobals()
    // 按帧执行的 requestAnimationFrame：一帧里排下的回调按注册顺序跑，回调里再排的留到下一帧
    let frame = []
    globalThis.requestAnimationFrame = callback => {
      if (!frame.length) setImmediate(() => { const run = frame; frame = []; for (const fn of run) fn(0) })
      frame.push(callback); return frame.length
    }
    const { state, stop } = await setupBrowserView()
    // restoreScroll 用 window.setTimeout 解除抑制；setup 之后再挂上 window
    globalThis.window = { addEventListener() {}, removeEventListener() {}, setTimeout: (...args) => setTimeout(...args) }
    const store = useFileStore()
    const tab = store.activeTab
    Object.assign(tab, { browseMode: 'explorer', isLoading: false })
    tab.files = [{ id: 1, name: 'x.mp4', path: 'D:/x.mp4', tag_ids: [] }, { id: 9, name: 'a.mp4', path: 'D:/a.mp4', tag_ids: [] }]
    const scroller = { scrollTop: 0, querySelector: () => ({ scrollIntoView() { scroller.scrollTop = 500 } }) }
    state.scrollerRef.value = scroller
    try {
      // 像 switchTab 那样先排下恢复到 0 的滚动，再返回已选中
      store.revealFileInWorkspace = async () => { state.restoreScroll(0); return { status: 'shown', tabId: store.activeTabId, index: 1 } }
      state.contextMenuTargetFile.value = tab.files[1]
      await state.showInWorkspace()
      await settle(); await settle()
      assert.equal(scroller.scrollTop, 500)

      // 滚之前同目录又在重载：等它落地、恢复完位置再滚
      scroller.scrollTop = 0
      store.revealFileInWorkspace = async () => { tab.isLoading = true; return { status: 'shown', tabId: store.activeTabId, index: 1 } }
      const showing = state.showInWorkspace()
      await settle(); await settle()
      assert.equal(scroller.scrollTop, 0)
      state.restoreScroll(0); tab.isLoading = false
      await showing
      await settle(); await settle()
      assert.equal(scroller.scrollTop, 500)
    } finally { stop(); await browser.restore() }
  })
  await test('UI-07 / CTX: the file menu acts on the file under the pointer, or on the whole selection', async () => {
    const store = useFileStore(), app = useAppStore(); app.workspaces = ['A']; app.activeWorkspace = 'A'
    const tab = store.activeTab; tab.workspace = 'A'; tab.browseMode = 'all'
    serveRows([row(1, 'cat.jpg'), row(2, 'dog.jpg'), row(3, 'dog2.jpg')])
    await store.search(); store.selectFile(1)
    tab.searchText = 'dog'; await store.search()
    const browser = fakeBrowserGlobals()
    const { state, emitted, stop } = await setupBrowserView()
    globalThis.window = new EventTarget()
    const event = { clientX: 0, clientY: 0 }
    try {
      // 查询没成功时选不上右键的文件，也不能落到原来的选择上
      tab.queryError = '搜索失败'
      state.handleFileContextMenu(store.files[0], event)
      assert.deepEqual([...state.contextMenuTargetIds.value], [2]); assert.deepEqual([...store.selectedIds], [1])
      tab.queryError = ''
      // 右键已选中的：连同被筛选挡住的一起
      store.selectFile(2, true)
      state.handleFileContextMenu(store.files[0], event)
      assert.deepEqual([...state.contextMenuTargetIds.value], [1, 2])
      await state.deleteContextMenuFiles()
      assert.deepEqual(emitted.at(-1)[1].map(file => file.id).sort(), [1, 2])
      // 选择整份换成多个：进入多选模式，下一次点击是追加
      store.clearSelection(); await nextTick(); assert.equal(state.multiSelectMode.value, false)
      store.selectedIds = new Set([1, 2]); await nextTick(); assert.equal(state.multiSelectMode.value, true)
      state.handleFileClick(3, {}); assert.deepEqual([...store.selectedIds], [1, 2, 3])
    } finally { stop(); await browser.restore() }
  })
  await test('UI-07: locate picks the nearest selected file and stays put once one is in view', async () => {
    const { revealDistance, centeredScrollTop, pickLocateTarget } = await server.ssrLoadModule('/src/utils/locate.ts')
    const view = (scrollTop, height = 600, maxScroll = 10000) => ({ scrollTop, height, maxScroll })
    const box = (top, height = 200) => ({ top, height })
    // 距离：完整可见为 0；被上沿或下沿切掉的是要滚的像素数；不到 1px 的差当作 0；比视口高且盖满视口算可见
    assert.equal(revealDistance(box(1000), view(900)), 0)
    assert.equal(revealDistance(box(700), view(900)), 200)
    assert.equal(revealDistance(box(1400), view(900)), 100)
    assert.equal(revealDistance(box(899.4), view(900)), 0)
    assert.equal(revealDistance(box(800, 900), view(900)), 0)
    assert.equal(revealDistance(box(1000, 900), view(900)), 400)
    // 居中：夹在可滚动范围内
    assert.equal(centeredScrollTop(box(1000), view(0)), 800)
    assert.equal(centeredScrollTop(box(100), view(500)), 0)
    assert.equal(centeredScrollTop(box(9900), view(0, 600, 9500)), 9500)
    assert.equal(centeredScrollTop(box(100), view(0, 600, -20)), 0)
    // 没有选中项：没有目标
    assert.equal(pickLocateTarget([], view(0)), null)
    // 眼前一个都没有：去最近的；上下等距取列表里靠前的（上方）；同一行里活动文件优先，否则取最左
    assert.deepEqual(pickLocateTarget([box(0), box(5000)], view(1000)), { index: 0, scroll: true })
    assert.deepEqual(pickLocateTarget([box(0), box(2000)], view(1500)), { index: 1, scroll: true })
    assert.deepEqual(pickLocateTarget([box(500), box(1900)], view(1000)), { index: 0, scroll: true })
    assert.deepEqual(pickLocateTarget([box(3000), box(3000), box(3000)], view(0)), { index: 0, scroll: true })
    assert.deepEqual(pickLocateTarget([box(3000), box(3000), box(3000)], view(0), 2), { index: 2, scroll: true })
    // 活动文件不在最近的那一行：不因为它改去更远的地方
    assert.deepEqual(pickLocateTarget([box(3000), box(9000)], view(0), 1), { index: 0, scroll: true })
    // 被视口边切掉一截的不算在眼前：它就是最近的
    assert.deepEqual(pickLocateTarget([box(450), box(4000)], view(0)), { index: 0, scroll: true })
    // 眼前已经有一个、别处还有：最近的就在眼前，不滚动，只闪眼前的那个，不去别处
    const spread = [box(0), box(2000), box(4000)]
    assert.deepEqual(pickLocateTarget(spread, view(0)), { index: 0, scroll: false })
    assert.deepEqual(pickLocateTarget(spread, view(1800)), { index: 1, scroll: false })
    assert.deepEqual(pickLocateTarget(spread, view(3800)), { index: 2, scroll: false })
    // 眼前的与被视口边切掉一截的并存：闪眼前的那个，不去凑齐被切的
    assert.deepEqual(pickLocateTarget([box(450), box(100, 100)], view(0)), { index: 1, scroll: false })
    // 眼前同一行有两个：一样近时活动文件优先；活动文件不在眼前时不影响
    const rows = [box(0), box(2000), box(2000), box(4000)]
    assert.deepEqual(pickLocateTarget(rows, view(1800)), { index: 1, scroll: false })
    assert.deepEqual(pickLocateTarget(rows, view(1800), 2), { index: 2, scroll: false })
    assert.deepEqual(pickLocateTarget(rows, view(1800), 3), { index: 1, scroll: false })
    // 滚到最近的那个之后再点：它已在眼前，停在原地，连点也不会换到别的选中项
    assert.deepEqual(pickLocateTarget(spread, view(1000)), { index: 1, scroll: true })
    const settled = view(centeredScrollTop(spread[1], view(1000)))
    for (let click = 0; click < 3; click++) assert.deepEqual(pickLocateTarget(spread, settled), { index: 1, scroll: false })
    // 都在眼前：不滚动，目标是离视口中心最近的；一样近时活动文件优先
    assert.deepEqual(pickLocateTarget([box(1000, 100), box(1250, 100)], view(1000)), { index: 1, scroll: false })
    assert.deepEqual(pickLocateTarget([box(1100, 100), box(1400, 100)], view(1000)), { index: 0, scroll: false })
    assert.deepEqual(pickLocateTarget([box(1100, 100), box(1400, 100)], view(1000), 1), { index: 1, scroll: false })
    assert.deepEqual(pickLocateTarget([box(1000)], view(900)), { index: 0, scroll: false })
  })
  await test('UI-07: the locate hook is optional and only loaded selections count as locatable', async () => {
    const store = useFileStore()
    // 视图还没挂载（没注册钩子），或注册时没带 locate：空操作
    assert.equal(await store.locateSelection(), false)
    const off = store.registerScrollHooks({ capture: () => 0, restore() {} })
    assert.equal(await store.locateSelection({ focus: true }), false)
    off()
    const calls = []
    const unregister = store.registerScrollHooks({ capture: () => 0, restore() {}, locate: async options => { calls.push(options); return true } })
    assert.equal(await store.locateSelection({ focus: true }), true)
    assert.deepEqual(calls, [{ focus: true }])
    unregister()
    assert.equal(await store.locateSelection(), false)
    // 选中项里在已加载列表里的才数得上；全都没加载时为 0
    fileApi.search = async () => ({ files: [{ id: 1, name: 'a', tag_ids: [] }, { id: 2, name: 'b', tag_ids: [] }], total: 1000, has_more: true })
    await store.search(); store.selectFile(1); store.selectFile(2, true)
    assert.equal(store.locatableSelectedCount, 2)
    fileApi.search = async () => ({ files: [{ id: 2, name: 'b', tag_ids: [] }, { id: 3, name: 'c', tag_ids: [] }], total: 1000, has_more: true })
    await store.search({ sort_by: 'size' })
    assert.equal(store.hiddenSelectedCount, 1); assert.equal(store.locatableSelectedCount, 1)
    const { state, stop } = await setupActions('/src/components/BrowserContextBar.vue')
    try {
      assert.equal(state.canLocate.value, true); assert.equal(state.locateTitle.value, '定位到选中项')
      store.selectFile(3, true)
      assert.equal(state.locateTitle.value, '定位到最近的选中项')
      // 不可用时点了也不调钩子；鼠标点（detail > 0）才要求移焦点
      const asked = []
      store.registerScrollHooks({ capture: () => 0, restore() {}, locate: async options => { asked.push(options); return true } })
      state.locateSelection({ detail: 1 }); state.locateSelection({ detail: 0 })
      await nextTick()
      assert.deepEqual(asked, [{ focus: true }, { focus: false }])
      fileApi.search = async () => ({ files: [{ id: 9, name: 'z', tag_ids: [] }], total: 1000, has_more: true })
      await store.search({ sort_by: 'name' })
      assert.equal(store.locatableSelectedCount, 0)
      assert.equal(state.canLocate.value, false); assert.equal(state.locateTitle.value, '选中项未显示')
      state.locateSelection({ detail: 1 }); await nextTick()
      assert.equal(asked.length, 2)
    } finally { stop() }
    const { readFile } = await import('node:fs/promises')
    const bar = await readFile(new URL('../src/components/BrowserContextBar.vue', import.meta.url), 'utf8')
    // 按钮在选择态的最左边、计数之前；类名是单独的字面量（界面布局文档的锚点）
    const toolbar = bar.slice(bar.indexOf('class="selection-toolbar"'), bar.indexOf('class="library-batch-actions"'))
    assert.ok(toolbar.indexOf('class="locate-btn"') > 0 && toolbar.indexOf('class="locate-btn"') < toolbar.indexOf('class="context-description"'))
  })
  await test('UI-07: locating scrolls the file area to centre the target, pulses it and waits for a pending reload', async () => {
    const browser = fakeBrowserGlobals()
    let frame = []
    globalThis.requestAnimationFrame = callback => {
      if (!frame.length) setImmediate(() => { const run = frame; frame = []; for (const fn of run) fn(0) })
      frame.push(callback); return frame.length
    }
    const { state, stop } = await setupBrowserView()
    globalThis.window = { addEventListener() {}, removeEventListener() {}, setTimeout: (...args) => setTimeout(...args) }
    const store = useFileStore()
    const tab = store.activeTab
    Object.assign(tab, { browseMode: 'all', isLoading: false })
    tab.files = Array.from({ length: 60 }, (_, i) => ({ id: i + 1, name: `${i}.jpg`, path: `D:/${i}.jpg`, tag_ids: [] }))
    // 虚拟网格：5 列、行高 224（卡片本体上下各留 12）、列表前面有 100px 的页头；视口高 600
    const area = {
      top: 0, sets: [],
      getViewport: () => ({ scrollTop: area.top, height: 600, maxScroll: 12 * 224 + 100 - 600 }),
      getRowGeometry: () => ({ top: 100, rowHeight: 224, columns: 5, inset: 12 }),
      setScrollTop: (top, options) => { area.top = top; area.sets.push([top, options]) },
    }
    const focused = []
    state.scrollerAreaRef.value = area
    state.scrollerRef.value = { offsetWidth: 0, querySelector: selector => ({ focus: options => focused.push([selector, options]) }) }
    try {
      // 没有选中项：不滚
      assert.equal(await state.locateSelection(), false); assert.deepEqual(area.sets, [])
      // 选中第 31、32 个（第 7 行，下标 30、31）和第 56 个（第 12 行）：最近的是第 7 行，
      // 卡片本体顶边 100 + 6 × 224 + 12 = 1456、高 200，居中 → 1456 + 100 − 300 = 1256；同一行里闪活动文件
      tab.selectedIds = new Set([31, 32, 56]); tab.activeId = 32
      assert.equal(await state.locateSelection({ focus: true }), true)
      assert.deepEqual(area.sets, [[1256, { sync: true }]])
      assert.equal(state.pulseId.value, 32)
      assert.deepEqual(focused, [['[role="option"][data-file-id="32"]', { preventScroll: true }]])
      // 再点：最近的已在眼前，不滚动、不去第 12 行，只再闪一次；不改选择与活动文件
      assert.equal(await state.locateSelection(), true)
      assert.equal(area.sets.length, 1); assert.equal(state.pulseId.value, 32)
      assert.equal(focused.length, 1)
      assert.deepEqual([...tab.selectedIds], [31, 32, 56]); assert.equal(tab.activeId, 32)
      // 手动滚到两处之间偏下的位置（视口 1900–2500）：第 7 行要滚 444，第 12 行（本体 2576–2776）要滚 276，
      // 去第 12 行；居中是 2576 + 100 − 300 = 2376，夹到最大可滚动位置 2188
      area.top = 1900
      assert.equal(await state.locateSelection(), true)
      assert.deepEqual(area.sets[1], [2188, { sync: true }]); assert.equal(state.pulseId.value, 56)
      // 都在眼前：只闪不滚
      area.top = 1256; tab.selectedIds = new Set([31]); tab.activeId = null
      assert.equal(await state.locateSelection(), true)
      assert.equal(area.sets.length, 2); assert.equal(state.pulseId.value, 31)
      // 列表视图的几何量：行高 48、行本体上下各 4；第 41 个 → 100 + 40 × 48 + 4 = 2024、高 40，居中 → 1744
      area.getRowGeometry = () => ({ top: 100, rowHeight: 48, columns: 1, inset: 4 })
      area.getViewport = () => ({ scrollTop: area.top, height: 600, maxScroll: 60 * 48 + 100 - 600 })
      area.top = 0; tab.selectedIds = new Set([41])
      assert.equal(await state.locateSelection(), true)
      assert.equal(area.sets[2][0], 1744)
      // 标签页正在重载：等它落地、恢复完滚动位置再滚；这期间的第二次点击不排队
      area.top = 0; area.sets.length = 0; tab.isLoading = true
      const waiting = state.locateSelection()
      await settle(); await settle()
      assert.deepEqual(area.sets, [])
      assert.equal(await state.locateSelection(), false)
      tab.isLoading = false
      assert.equal(await waiting, true)
      assert.equal(area.sets.length, 1)
      // 等待期间用户把焦点移到了别处（去输入框里打字）：照常滚动，不抢焦点
      area.top = 0; area.sets.length = 0; focused.length = 0; tab.isLoading = true
      const button = {}, input = {}
      globalThis.document.activeElement = button
      const late = state.locateSelection({ focus: true })
      await settle(); await settle()
      globalThis.document.activeElement = input
      tab.isLoading = false
      assert.equal(await late, true)
      assert.equal(area.sets.length, 1); assert.deepEqual(focused, [])
      // 焦点没动过：移到目标卡片上
      area.top = 0
      assert.equal(await state.locateSelection({ focus: true }), true)
      assert.equal(focused.length, 1)
      delete globalThis.document.activeElement
      // 等待期间切走了标签页：放弃
      area.sets.length = 0; tab.isLoading = true
      const abandoned = state.locateSelection()
      await settle(); await settle()
      await store.addTab()
      tab.isLoading = false
      assert.equal(await abandoned, false); assert.deepEqual(area.sets, [])

      // 资源管理器：不虚拟化，直接量单元格；滚动容器就是 scrollerRef
      const current = store.activeTab
      Object.assign(current, { browseMode: 'explorer', isLoading: false })
      current.files = [{ id: 1, name: 'a', path: 'D:/a', tag_ids: [] }, { id: 2, name: 'b', path: 'D:/b', tag_ids: [] }]
      current.selectedIds = new Set([2]); current.activeId = 2
      const root = { scrollTop: 0, clientHeight: 500, scrollHeight: 3000, offsetWidth: 0, querySelector: () => null }
      state.scrollerRef.value = root
      // ref 里取出来的是响应式代理：单元格的定位祖先要指向同一个对象，才走得到滚动容器
      const scroller = state.scrollerRef.value
      const cell = (id, offsetTop) => ({ dataset: { fileId: String(id) }, offsetTop, offsetHeight: 240, offsetParent: scroller })
      root.querySelectorAll = () => [cell(1, 400), cell(2, 1600)]
      assert.equal(await state.locateSelection(), true)
      assert.equal(scroller.scrollTop, 1600 + 120 - 250); assert.equal(state.pulseId.value, 2)
      // 单元格与滚动容器之间隔着一层定位祖先：偏移逐层累加
      const grid = { offsetTop: 300, offsetParent: scroller }
      root.querySelectorAll = () => [{ dataset: { fileId: '2' }, offsetTop: 900, offsetHeight: 240, offsetParent: grid }]
      scroller.scrollTop = 0
      assert.equal(await state.locateSelection(), true)
      assert.equal(scroller.scrollTop, 1200 + 120 - 250)
    } finally { stop(); await browser.restore() }
  })
  ElMessage.success = silentSuccess; ElMessage.warning = silentWarning
  console.log(JSON.stringify({ tests: results.length, results }))
} finally {
  await server.close()
}
