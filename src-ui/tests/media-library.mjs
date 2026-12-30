// 媒体库的前端用例（TEST-017）：用 Vite SSR 执行真实的 Pinia actions，网络接口全部替换成桩。
// 媒体库不属于任何工作区（范围是可以跨工作区的多个目录），从侧栏进出媒体库视角，不是浏览模式之一。
import assert from 'node:assert/strict'
import { createServer } from 'vite'
import { createPinia, getActivePinia, setActivePinia } from 'pinia'
import { createSSRApp, effectScope, h, nextTick, reactive, ssrContextKey } from 'vue'
import { renderToString } from 'vue/server-renderer'
import ElementPlus, { ElMessage, ElMessageBox, ID_INJECTION_KEY, ZINDEX_INJECTION_KEY } from 'element-plus'

const storage = new Map()
globalThis.localStorage = {
  getItem: key => storage.get(key) ?? null,
  setItem: (key, value) => storage.set(key, String(value)),
  removeItem: key => storage.delete(key),
  key: index => [...storage.keys()][index] ?? null,
  get length() { return storage.size },
}
// 提示在 Node 里没有 DOM 可挂：换成记录，用例可以核对给用户看的那句话
const messages = []
for (const kind of ['success', 'warning', 'error']) ElMessage[kind] = text => { messages.push([kind, text]) }

const server = await createServer({ server: { middlewareMode: true }, appType: 'custom' })
const results = []
try {
  const { useFileStore } = await server.ssrLoadModule('/src/stores/files.ts')
  const { useAppStore } = await server.ssrLoadModule('/src/stores/app.ts')
  const {
    useTagStore, flattenWithoutFacetValues, countDescendants, isLibraryTag, isExclusiveFacet,
  } = await server.ssrLoadModule('/src/stores/tags.ts')
  const { useLibraryStore } = await server.ssrLoadModule('/src/stores/library.ts')
  const { fileApi } = await server.ssrLoadModule('/src/api/files.ts')
  const { folderApi } = await server.ssrLoadModule('/src/api/folders.ts')
  const { tagApi } = await server.ssrLoadModule('/src/api/tags.ts')
  const { libraryApi } = await server.ssrLoadModule('/src/api/library.ts')
  const {
    MAX_TABS, TABS_KEY, createTab, defaultLibraryView, fromPersisted, isLibraryWall, isTagLitInLibrary, loadPersistedTabs,
    tabTitle, toPersisted,
  } = await server.ssrLoadModule('/src/stores/browserTabs.ts')
  const { parseMediaYear } = await server.ssrLoadModule('/src/utils/mediaName.ts')
  const { buildValueOptions, collectFacetValues } = await server.ssrLoadModule('/src/utils/valuePicker.ts')
  const { describeFacetIssues, describeFacetTidy, hasFacetIssues } = await server.ssrLoadModule('/src/utils/facetTidy.ts')
  const { pickFacetTrees, collectTreeIds, useVisibleTagTree } = await server.ssrLoadModule('/src/composables/useVisibleTagTree.ts')
  const {
    describeLibraryDeletion, isOutsideFileWorkspace, libraryWording, outermostRoots, quoteNames, rootState,
  } = await server.ssrLoadModule('/src/utils/libraryDisplay.ts')
  const {
    buildCrossFilterRows, buildCrossFilterScopes, crossFilterNarrowing, describeCrossFilterChip,
    sortFacetValues, toggleCrossFilterCond,
  } = await server.ssrLoadModule('/src/utils/crossFilter.ts')
  const { resetThumbnailMemory } = await server.ssrLoadModule('/src/composables/useThumbnail.ts')
  const { coverMemory } = await server.ssrLoadModule('/src/utils/coverMemory.ts')

  const test = async (name, run) => {
    storage.clear(); setActivePinia(createPinia()); messages.length = 0
    // 封面状态的跨实例记忆是模块级的，不清掉会在用例之间串扰
    resetThumbnailMemory(); coverMemory.reset()
    await run()
    results.push({ name, passed: true }); console.log(`PASS ${name}`)
  }
  // 等排队的微任务与已发出的桩请求都落地
  const flush = () => new Promise(resolve => setTimeout(resolve, 0))
  const plain = view => ({ ...view, conds: [...view.conds] })
  tagApi.getAll = async () => []
  tagApi.getOrder = async () => null
  tagApi.setOrder = async () => {}
  // 交叉筛选条的收窄结果：默认什么都不收窄，免得挂了 LibraryView 的用例打到真实网络
  const noFacetCounts = async () => ({ facets: {} })
  libraryApi.facetCounts = noFacetCounts

  // 「电影」库：类型（分类）、导演、演员（人物）三个维度；「收藏」是普通的顶级标签
  const TAGS = [
    { id: 10, name: '导演', parent_id: null, facet_kind: 'person' },
    { id: 11, name: '张艺谋', parent_id: 10 },
    { id: 12, name: '冯小刚', parent_id: 10 },
    { id: 20, name: '演员', parent_id: null, facet_kind: 'person' },
    { id: 21, name: '巩俐', parent_id: 20 },
    { id: 30, name: '类型', parent_id: null, facet_kind: 'category' },
    { id: 31, name: '剧情', parent_id: 30 },
    { id: 32, name: '文艺片', parent_id: 31 },
    { id: 40, name: '收藏', parent_id: null },
  ].map(tag => ({ file_count: 0, created_at: '', color: '#6366f1', ...tag }))
  const LIBRARY = {
    id: 1, name: '电影', roots: ['A/movies'], card_style: 'poster',
    media_types: ['video'], icon: null, position: 0, facet_ids: [30, 10, 20],
  }

  /**
   * 当前标签页停在「电影」库的某个位置上，库清单与标签树（全部工作区的那一棵）都已到位。
   *
   * @param view 位置里要覆盖的字段
   */
  function setup(view = {}) {
    const store = useFileStore(), app = useAppStore(), tags = useTagStore(), library = useLibraryStore()
    app.workspaces = ['A']; app.activeWorkspace = 'A'
    const tab = store.activeTab
    tab.workspace = 'A'; tab.isGlobalView = false
    tags.tags = TAGS.map(tag => ({ ...tag })); tags.loadedRoot = ''
    library.libraries = [{ ...LIBRARY, roots: [...LIBRARY.roots], facet_ids: [...LIBRARY.facet_ids] }]
    tab.browseMode = 'library'
    tab.library = { ...defaultLibraryView(), libraryId: 1, ...view }
    const queries = []
    fileApi.search = async query => {
      queries.push(query)
      return {
        files: [{ id: 1, name: 'a.mp4', type: 'video', tag_ids: [31] }, { id: 2, name: 'b.mp4', type: 'video', tag_ids: [] }],
        total: 2,
        has_more: false,
      }
    }
    return { store, app, tags, library, tab, queries }
  }

  // ── 查询 ──

  await test('TEST-017: library query carries scope, types and expanded tag groups, never panel tags', async () => {
    const { store, tab, queries } = setup({ facetId: 30, valueId: 31, conds: [11] })
    tab.searchQuery = { tags: [40], match_all_tags: true }
    tab.searchText = '红'
    await store.search()
    const query = queries.at(-1)
    // 范围是库的全部范围目录，与标签页记着的工作区无关
    assert.deepEqual(query.roots, ['A/movies'])
    assert.equal(query.root, undefined)
    assert.deepEqual(query.types, ['video'])
    assert.deepEqual(query.tag_groups, [[31, 32], [11]])
    assert.equal(query.include_title, true)
    assert.equal(query.with_media_meta, true)
    assert.equal(query.text, '红')
    assert.equal(query.tags, undefined)
    assert.equal(query.match_all_tags, undefined)
    assert.equal(query.missing_facets, undefined)
    // 搜索栏选了库不收录的类型：媒体库只列收录的类型，这个筛选直接清掉，照旧只查库收录的类型
    tab.searchType = 'image'
    await store.search()
    assert.equal(tab.searchType, '')
    assert.deepEqual(queries.at(-1).types, ['video'])
    assert.deepEqual(queries.at(-1).tag_groups, [[31, 32], [11]])
    // 库只收视频：类型下拉不显示，选中「视频」与「全部」等价，同样清掉
    tab.searchType = 'video'
    await store.search()
    assert.equal(tab.searchType, '')
    assert.deepEqual(queries.at(-1).types, ['video'])
  })

  await test('entering a library or narrowing its types drops a type filter the library does not include', async () => {
    const { store, library, tab, queries } = setup()
    // 工作区里按「文档」筛着，从侧栏进库：库只收视频，筛选回到「全部」
    tab.browseMode = 'all'; tab.returnMode = 'all'; tab.searchType = 'doc'
    await store.openLibrary(1)
    assert.equal(tab.searchType, '')
    // 库收录了图片，按图片筛着；库设置里取消勾选图片后，重载时清掉这个筛选，列表只查视频
    library.libraries = [{ ...LIBRARY, media_types: ['video', 'image'], facet_ids: [...LIBRARY.facet_ids] }]
    tab.searchType = 'image'
    await store.search()
    assert.equal(tab.searchType, 'image')
    assert.deepEqual(queries.at(-1).types, ['image'])
    library.libraries = [{ ...LIBRARY, facet_ids: [...LIBRARY.facet_ids] }]
    await store.search()
    assert.equal(tab.searchType, '')
    assert.deepEqual(queries.at(-1).types, ['video'])
  })

  await test('TEST-017: unsorted list asks for files missing any facet that still exists', async () => {
    const { store, tags, queries } = setup({ unsorted: true })
    await store.search()
    assert.deepEqual(queries.at(-1).missing_facets, [30, 10, 20])
    assert.deepEqual(queries.at(-1).tag_groups, [])
    // 「演员」不再是维度：不再算作缺的那一项
    tags.tags = tags.tags.map(tag => (tag.id === 20 ? { ...tag, facet_kind: null } : tag))
    await store.search()
    assert.deepEqual(queries.at(-1).missing_facets, [30, 10])
  })

  await test('TEST-017: name sorts by title inside a library, year falls back to name elsewhere', async () => {
    const { store, tab, queries } = setup()
    store.sortBy = 'name'; await store.search()
    assert.equal(queries.at(-1).sort_by, 'title')
    store.sortBy = 'year'; store.sortDesc = true; await store.search()
    assert.equal(queries.at(-1).sort_by, 'year'); assert.equal(queries.at(-1).sort_desc, true)
    tab.browseMode = 'all'; await store.search()
    const plainQuery = queries.at(-1)
    assert.equal(plainQuery.sort_by, 'name')
    assert.equal(plainQuery.root, 'A')
    // 媒体库写进 searchQuery 的字段不带到其他模式
    for (const key of ['tag_groups', 'missing_facets', 'include_title', 'with_media_meta']) assert.equal(plainQuery[key], undefined)
    store.sortBy = 'size'; await store.search()
    assert.equal(queries.at(-1).sort_by, 'size')
  })

  await test('TEST-017: conditions and reloads keep the selection, another value page clears it', async () => {
    const { store, tags, queries } = setup({ facetId: 30, valueId: 31 })
    await store.search(); store.selectFile(1)
    await store.setLibraryView({})
    assert.equal(store.selectedCount, 1)
    await store.setLibraryView({ conds: [11] })
    assert.equal(store.selectedCount, 1)
    // 标签树里多了一个子标签：展开出来的后代变了，条件本身没变
    tags.tags = [...tags.tags, { id: 33, name: '公路片', parent_id: 31, file_count: 0, created_at: '' }]
    await store.setLibraryView({})
    assert.equal(store.selectedCount, 1)
    assert.deepEqual([...queries.at(-1).tag_groups[0]].sort(), [31, 32, 33])
    await store.clearLibraryFilters()
    assert.equal(store.selectedCount, 1)
    // 另一个取值页是另一个地方
    await store.setLibraryView({ facetId: 10, valueId: 11 })
    assert.equal(store.selectedCount, 0)
  })

  // ── 跳到取值页与返回（UI-09-06 → UI-04） ──

  await test('UI-04: jumping to a value page can go back to the same position, search, selection and scroll', async () => {
    const { store, tab, queries } = setup({ conds: [40] })
    const scrolled = []
    let top = 0
    store.registerScrollHooks({ capture: () => top, restore: value => scrolled.push(value) })
    tab.searchText = '红'; tab.searchType = 'video'
    await store.search()
    assert.equal(store.libraryBackOf(tab), undefined)
    store.selectFile(2); store.selectFile(1, true); top = 640

    await store.applyLibraryTag(31)
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: 30, valueId: 31, conds: [], unsorted: false })
    // 取值页列出名下全部文件：不带上一页的搜索词与类型
    assert.equal(tab.searchText, ''); assert.equal(queries.at(-1).text, undefined)
    assert.equal(store.selectedCount, 0); assert.equal(store.tabList.length, 1)
    // 从页头看起
    assert.equal(scrolled.at(-1), 0)
    // 再跳一次，逐页返回；在这期间改的标签、删的文件，返回后也对得上
    store.selectFile(1); top = 80
    await store.applyLibraryTag(11)
    assert.equal(tab.libraryBack.length, 2)
    // 点的就是正停着的这一页：不多记一页
    await store.applyLibraryTag(11); assert.equal(tab.libraryBack.length, 2)
    await store.goBackLibrary()
    assert.equal(tab.library.valueId, 31); assert.deepEqual([...tab.selectedIds], [1]); assert.equal(scrolled.at(-1), 80)
    store.removeFile(2)
    await store.goBackLibrary()
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [40], unsorted: false })
    assert.equal(tab.searchText, '红'); assert.equal(queries.at(-1).text, '红')
    assert.deepEqual([...tab.selectedIds], [1]); assert.equal(tab.activeId, 1)
    assert.equal(scrolled.at(-1), 640); assert.equal(tab.scrollTop, 640)
    assert.equal(store.libraryBackOf(tab), undefined)
    // 没有上一页：什么都不做
    const count = queries.length
    await store.goBackLibrary(); assert.equal(queries.length, count)
    // 不落盘
    await store.applyLibraryTag(31)
    assert.equal(fromPersisted(toPersisted(tab)).libraryBack.length, 0)
  })

  await test('UI-04: going back reloads as deep as before and keeps filtered-out selections', async () => {
    const { store, tab } = setup()
    const rows = Array.from({ length: 1200 }, (_, index) => ({ id: index + 1, name: `${index + 1}.mp4`, tag_ids: [31] }))
    const queries = []
    fileApi.search = async query => {
      queries.push(query)
      const list = rows.filter(row => !query.text || row.name.includes(query.text)).map(row => ({ ...row, tag_ids: [...row.tag_ids] }))
      const files = list.slice(query.offset ?? 0, (query.offset ?? 0) + (query.limit ?? 500))
      return { files, total: list.length, has_more: (query.offset ?? 0) + files.length < list.length }
    }
    tab.searchText = '7.mp4'; await store.search(); store.selectFile(7)
    tab.searchText = ''; await store.search(); await store.loadMore()
    store.selectFile(900, true)
    tab.searchText = '9'; await store.search()
    assert.deepEqual([...tab.selectedIds], [7, 900]); assert.equal(store.hiddenSelectedCount, 1)
    await store.applyLibraryTag(31)
    // 离开期间改了被挡住的那个文件的标签：返回后是新的
    store.addTagsToFiles([7], [21]); await flush()
    await store.goBackLibrary()
    assert.deepEqual([...tab.selectedIds], [7, 900]); assert.equal(store.hiddenSelectedCount, 1)
    assert.deepEqual(store.selectedFiles[0].tag_ids, [31, 21])

    tab.searchText = ''; await store.search(); await store.loadMore()
    assert.equal(tab.files.length, 1000)
    await store.applyLibraryTag(31); assert.equal(queries.at(-1).limit, 500)
    await store.goBackLibrary()
    assert.equal(queries.at(-1).limit, 1000); assert.equal(tab.files.length, 1000)
  })

  await test('UI-04: a pinned tab opens value pages in new tabs, and going back returns to it', async () => {
    const { store, tab, tags } = setup({ conds: [40] })
    tab.searchText = '红'; tab.returnMode = 'explorer'
    await store.search(); store.selectFile(1)
    store.setTabPinned(tab.id, true)
    await store.applyLibraryTag(31)
    // 固定页原样不动，新标签页停在取值页
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [40], unsorted: false })
    assert.equal(tab.searchText, '红'); assert.deepEqual([...tab.selectedIds], [1]); assert.equal(tab.libraryBack.length, 0)
    const opened = store.activeTab
    assert.notEqual(opened.id, tab.id); assert.equal(store.tabList.length, 2)
    assert.equal(opened.pinned, false); assert.equal(opened.browseMode, 'library'); assert.equal(opened.returnMode, 'explorer')
    assert.equal(opened.library.valueId, 31); assert.equal(opened.searchText, ''); assert.equal(opened.loaded, true)
    // 返回：切回固定页，新标签页留着，还能再返回
    assert.equal(store.libraryBackTab(store.libraryBackOf(opened)).id, tab.id)
    await store.goBackLibrary()
    assert.equal(store.activeTabId, tab.id); assert.deepEqual([...tab.selectedIds], [1]); assert.equal(store.tabList.length, 2)
    // 每次都另开；固定页已停在这一页上时只刷新
    await store.applyLibraryTag(31); assert.equal(store.tabList.length, 3)
    store.setTabPinned(store.activeTabId, true)
    await store.applyLibraryTag(31); assert.equal(store.tabList.length, 3)

    // 原标签页关掉了：在原地恢复那一页
    await store.switchTab(opened.id)
    await store.closeTab(tab.id, true)
    await store.goBackLibrary()
    assert.equal(store.activeTabId, opened.id); assert.deepEqual(opened.library.conds, [40])
    assert.equal(opened.searchText, '红'); assert.deepEqual([...opened.selectedIds], [1])
    assert.equal(tags.selectedTagIds.size, 0)

    // 标签页已满：只提示上限，不动固定页
    store.setTabPinned(opened.id, true)
    while (store.tabList.length < MAX_TABS) {
      const extra = createTab({ workspace: 'A' }); store.tabs.set(extra.id, extra); store.tabOrder.push(extra.id)
    }
    const hits = store.tabLimitHits
    await store.applyLibraryTag(11)
    assert.equal(store.tabLimitHits, hits + 1); assert.equal(store.tabList.length, MAX_TABS)
    assert.deepEqual(opened.library.conds, [40])
  })

  await test('UI-04: a file completed in the unsorted list stays selected after going back', async () => {
    const { store, tab } = setup({ unsorted: true })
    let rows = [{ id: 1, name: '1.mp4', tag_ids: [] }, { id: 2, name: '2.mp4', tag_ids: [] }]
    fileApi.search = async () => ({ files: rows.map(item => ({ ...item, tag_ids: [...item.tag_ids] })), total: rows.length, has_more: false })
    await store.search(); store.selectFile(1)
    // 维度都补全了：服务端不再列它，还选着所以留在清单里
    rows = rows.slice(1); store.addTagsToFiles([1], [11, 21, 31]); await flush()
    assert.deepEqual(store.files.map(file => file.id), [1, 2])
    await store.applyLibraryTag(31); await store.goBackLibrary()
    assert.equal(tab.library.unsorted, true); assert.deepEqual([...tab.selectedIds], [1])
    assert.equal(store.selectedFiles.length, 1)
  })

  await test('UI-04: the back page follows merged values and is gone with its library', async () => {
    const { store, tab, library, tags } = setup({ facetId: 10, valueId: 11 })
    library.libraries = [...library.libraries, { ...LIBRARY, id: 2, name: '纪录片' }]
    await store.search(); store.selectFile(1)
    await store.applyLibraryTag(31)
    // 上一页的取值并入了另一个
    tags.tags = tags.tags.filter(tag => tag.id !== 11); store.replaceTagInAllFiles(11, 12)
    await store.goBackLibrary(); assert.equal(tab.library.valueId, 12)
    // 上一页的取值被删了：退回它的维度墙，不带选择
    store.selectFile(1); await store.applyLibraryTag(31)
    tags.tags = tags.tags.filter(tag => tag.id !== 12)
    await store.goBackLibrary()
    assert.equal(isLibraryWall(tab.library), true); assert.equal(store.selectedCount, 0)
    // 换到别的库、再换回来：不再有上一页
    await store.applyLibraryTag(31); assert.ok(store.libraryBackOf(tab))
    await store.openLibrary(2); assert.equal(store.libraryBackOf(tab), undefined)
    await store.openLibrary(1); assert.equal(store.libraryBackOf(tab), undefined)
  })

  await test('UI-04: the back button shows on the current tab only and names its destination', async () => {
    const { store, tab } = setup()
    const { default: component } = await server.ssrLoadModule('/src/components/BrowserTabsBar.vue')
    const render = async () => {
      const ssrApp = createSSRApp(component).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      return renderToString(ssrApp)
    }
    await store.search()
    assert.doesNotMatch(await render(), /tab-back-btn/)
    await store.applyLibraryTag(31)
    let markup = await render()
    assert.equal(markup.match(/tab-back-btn/g).length, 1); assert.match(markup, /aria-label="返回“电影”"/)
    // 切到别的标签页：不显示
    await store.addTab({ workspace: 'A', browseMode: 'library' })
    assert.doesNotMatch(await render(), /tab-back-btn/)
    // 从固定的标签页跳来：写它的名字
    store.setTabPinned(tab.id, true); store.renameTab(tab.id, '片库')
    await store.switchTab(tab.id); await store.applyLibraryTag(11)
    markup = await render()
    assert.match(markup, /aria-label="返回“片库”"/)
  })

  await test('library wall lists no files and stray values fall back to their wall', async () => {
    const { store, tab, queries } = setup({ facetId: 30, valueId: 31 })
    await store.search()
    const before = queries.length
    await store.setLibraryView({ valueId: null })
    assert.equal(queries.length, before)
    assert.equal(isLibraryWall(tab.library), true)
    assert.equal(tab.files.length, 0); assert.equal(store.isLoading, false)
    await store.setLibraryView({ facetId: 10, valueId: 12 })
    assert.deepEqual(queries.at(-1).tag_groups, [[12]])
    // 「巩俐」不是导演：退回导演墙，不发文件查询
    const count = queries.length
    await store.setLibraryView({ valueId: 21 })
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: 10, valueId: null, conds: [], unsorted: false })
    assert.equal(queries.length, count)
  })

  await test('library position falls back when its library is gone', async () => {
    const { store, tab, library, queries } = setup({ facetId: 10, valueId: 11 })
    library.libraries = [{ ...LIBRARY, id: 2, name: '纪录片', roots: ['A/docs', 'B'], facet_ids: [30] }]
    await store.search()
    assert.deepEqual(plain(tab.library), { libraryId: 2, facetId: null, valueId: null, conds: [], unsorted: false })
    assert.deepEqual(queries.at(-1).roots, ['A/docs', 'B'])
    library.libraries = []
    const count = queries.length
    await store.search()
    assert.equal(tab.library.libraryId, null)
    assert.equal(queries.length, count)
    assert.equal(tab.files.length, 0)
  })

  await test('library reload fetches libraries and tags first, and a failure keeps the position', async () => {
    const store = useFileStore(), app = useAppStore()
    app.workspaces = ['A']; app.activeWorkspace = 'A'
    const tab = store.activeTab
    tab.workspace = 'A'; tab.browseMode = 'library'
    tab.library = { ...defaultLibraryView(), libraryId: 1, facetId: 30, valueId: 31 }
    const calls = []
    const tagRoots = []
    libraryApi.list = async () => { throw new Error('offline') }
    tagApi.getAll = async root => { tagRoots.push(root); return TAGS }
    fileApi.search = async query => { calls.push(query); return { files: [], total: 0, has_more: false } }
    await store.reloadCurrentView()
    // 标签树取全部工作区的那一棵（不带工作区根）
    assert.deepEqual(tagRoots, [undefined])
    assert.match(tab.queryError, /媒体库加载失败/)
    assert.equal(tab.library.valueId, 31)
    assert.equal(calls.length, 0)
    libraryApi.list = async (...args) => { calls.push(['list', ...args]); return [LIBRARY] }
    await store.reloadCurrentView()
    // 库清单只有一份（不带工作区）；标签树已经到位，不再重取
    assert.deepEqual(calls[0], ['list'])
    assert.deepEqual(tagRoots, [undefined])
    assert.deepEqual(calls[1].tag_groups, [[31, 32]])
    assert.equal(tab.queryError, ''); assert.equal(tab.isLoading, false)
    tagApi.getAll = async () => []
  })

  // ── 标签顺序 ──

  await test('tag order comes from the workspace data, and a reorder is saved before the next reload', async () => {
    const tags = useTagStore()
    const saved = []
    let order = [40, 10, 999]
    tagApi.getAll = async () => TAGS.map(tag => ({ ...tag }))
    tagApi.getOrder = async root => { assert.equal(root, 'A'); return order }
    tagApi.setOrder = async (root, ids) => { await flush(); order = ids; saved.push([root, ids]) }
    try {
      await tags.loadTags('A')
      // 已删除的标签不占位，没排过的接在后面；只是读取，不写回
      assert.deepEqual(tags.orderedTags.map(tag => tag.id), [40, 10, 11, 12, 20, 21, 30, 31, 32])
      assert.deepEqual(saved, [])
      tags.reorderTags(20, 40)
      await tags.reloadTags()
      assert.deepEqual(saved, [['A', [20, 40, 10, 11, 12, 21, 30, 31, 32]]])
      assert.deepEqual(tags.orderedTags.map(tag => tag.id), saved[0][1])
    } finally {
      tagApi.getAll = async () => []
      tagApi.getOrder = async () => null
      tagApi.setOrder = async () => {}
    }
  })

  await test('a reorder made while tags are reloading is kept', async () => {
    const tags = useTagStore()
    let release
    tagApi.getAll = async () => TAGS.map(tag => ({ ...tag }))
    try {
      await tags.loadTags('A')
      tagApi.getAll = () => new Promise(resolve => { release = () => resolve(TAGS.map(tag => ({ ...tag }))) })
      const reload = tags.reloadTags()
      await flush()
      tags.reorderTags(40, 10)
      release(); await reload
      assert.equal(tags.orderedTags[0].id, 40)
    } finally { tagApi.getAll = async () => [] }
  })

  await test('tag orders kept in the browser by older versions are uploaded once, never over a saved one', async () => {
    const tags = useTagStore()
    const saved = []
    storage.set('taghive:tag-order:D:/a', '[3,1]')
    storage.set('taghive:tag-order:D:/b', '[2,4]')
    storage.set('taghive:tag-order:__global__', '[5]')
    storage.set('taghive:other', 'x')
    tagApi.getOrder = async root => (root === 'D:/b' ? [9] : null)
    tagApi.setOrder = async (root, ids) => { if (!root) throw new Error('offline'); saved.push([root, ids]) }
    try {
      await tags.migrateLegacyTagOrders()
      assert.deepEqual(saved, [['D:/a', [3, 1]]])
      // 没传上去的留着，下次再传
      assert.deepEqual([...storage.keys()].sort(), ['taghive:other', 'taghive:tag-order:__global__'])
    } finally {
      tagApi.getOrder = async () => null
      tagApi.setOrder = async () => {}
    }
  })

  // ── 位置的移动 ──

  await test('applyLibraryTag routes facets, values, descendants and plain tags', async () => {
    const { store, tab } = setup()
    await store.applyLibraryTag(10)
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: 10, valueId: null, conds: [], unsorted: false })
    await store.applyLibraryTag(11)
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: 10, valueId: 11, conds: [], unsorted: false })
    // 取值的后代：进所属取值的页面，后代作为附加条件；再点一次去掉
    await store.applyLibraryTag(32)
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: 30, valueId: 31, conds: [32], unsorted: false })
    await store.applyLibraryTag(32)
    assert.deepEqual(tab.library.conds, [])
    await store.applyLibraryTag(40)
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: 30, valueId: 31, conds: [40], unsorted: false })
    // 在取值墙上点普通标签：回到「全部」再加条件
    await store.applyLibraryTag(20)
    await store.applyLibraryTag(40)
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [40], unsorted: false })
  })

  await test('Esc steps back one level at a time', async () => {
    const { store, tab } = setup({ facetId: 30, valueId: 31, conds: [11, 21] })
    assert.equal(store.stepBackLibraryView(), true); assert.deepEqual(tab.library.conds, [11])
    assert.equal(store.stepBackLibraryView(), true); assert.deepEqual(tab.library.conds, [])
    assert.equal(store.stepBackLibraryView(), true); assert.equal(isLibraryWall(tab.library), true)
    assert.equal(store.stepBackLibraryView(), true)
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [], unsorted: false })
    assert.equal(store.stepBackLibraryView(), false)
    assert.equal(store.stepBackLibraryView('closed-tab'), false)
    await flush()
  })

  await test('typing a search on a wall moves back to the whole library', async () => {
    const { store, tab } = setup({ facetId: 10 })
    assert.equal(store.leaveLibraryWallForSearch(), false)
    tab.searchText = '活着'
    assert.equal(store.leaveLibraryWallForSearch('closed-tab'), false)
    assert.equal(store.leaveLibraryWallForSearch(), true)
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [], unsorted: false })
    assert.equal(store.leaveLibraryWallForSearch(), false)
  })

  await test('tag and file changes batch into one library refresh', async () => {
    const { store, library, queries } = setup({ facetId: 30, valueId: 31 })
    await store.search()
    const count = queries.length, revision = library.revision
    store.queueLibraryRefresh(); store.queueLibraryRefresh(); store.queueLibraryRefresh()
    await flush()
    assert.equal(library.revision, revision + 1)
    assert.equal(queries.length, count + 1)
  })

  // ── 标签页 ──

  await test('TEST-017: library views survive persistence and invalid ones fall back', async () => {
    const tab = useFileStore().activeTab
    tab.browseMode = 'library'
    tab.returnMode = 'explorer'
    tab.library = { libraryId: 3, facetId: 10, valueId: 11, conds: [21, 31], unsorted: false }
    const restored = fromPersisted(toPersisted(tab))
    assert.equal(restored.browseMode, 'library')
    // 离开媒体库时回到的浏览模式也跟着落盘
    assert.equal(restored.returnMode, 'explorer')
    assert.deepEqual(plain(restored.library), { libraryId: 3, facetId: 10, valueId: 11, conds: [21, 31], unsorted: false })

    storage.set(TABS_KEY, JSON.stringify({
      tabs: [
        { id: 't1', workspace: 'A', browseMode: 'library', library: { libraryId: 3, facetId: 10, valueId: 11, conds: [21] } },
        { id: 't2', workspace: 'A', browseMode: 'library', library: 'broken' },
        { id: 't3', workspace: 'A', browseMode: 'library', library: { libraryId: -1, facetId: 'x', valueId: 5, conds: ['a', 2, 2], unsorted: 'yes' } },
        { id: 't4', workspace: 'A', browseMode: 'library', library: { libraryId: 3, facetId: 10, conds: [21] } },
        { id: 't5', workspace: 'A', browseMode: 'library', library: { libraryId: 3, unsorted: true, facetId: 10, conds: [21] } },
        { id: 't6', workspace: 'A', browseMode: 'tree', returnMode: 'library' },
      ],
      activeId: 't1',
    }))
    const { tabs } = loadPersistedTabs()
    assert.deepEqual(tabs.map(item => item.browseMode), ['library', 'library', 'library', 'library', 'library', 'tree'])
    // 旧数据没有 returnMode：回到全部文件；returnMode 不能是 library
    assert.deepEqual(tabs.map(item => item.returnMode), ['all', 'all', 'all', 'all', 'all', 'tree'])
    assert.deepEqual(tabs[0].library, { libraryId: 3, facetId: 10, valueId: 11, conds: [21], unsorted: false })
    assert.deepEqual(tabs[1].library, defaultLibraryView())
    assert.deepEqual(tabs[2].library, { libraryId: null, facetId: null, valueId: null, conds: [2], unsorted: false })
    // 取值墙不带附加条件；未整理清单不带取值与条件，可以带一个维度（只看缺这个维度的）
    assert.deepEqual(tabs[3].library, { libraryId: 3, facetId: 10, valueId: null, conds: [], unsorted: false })
    assert.deepEqual(tabs[4].library, { libraryId: 3, facetId: 10, valueId: null, conds: [], unsorted: true })

    // 重启后标签页回到原来的位置
    setActivePinia(createPinia())
    const store = useFileStore()
    assert.equal(store.activeTab.id, 't1')
    assert.equal(store.activeTab.browseMode, 'library')
    assert.deepEqual(plain(store.activeTab.library), { libraryId: 3, facetId: 10, valueId: 11, conds: [21], unsorted: false })
  })

  await test('tab titles and tag highlights follow the library position', async () => {
    const { tab, library } = setup({ facetId: 10, valueId: 11 })
    assert.equal(tabTitle(tab, library.tabTitleOf), '电影：张艺谋')
    tab.library = { ...defaultLibraryView(), libraryId: 1, facetId: 10 }
    assert.equal(tabTitle(tab, library.tabTitleOf), '电影：导演')
    tab.library = { ...defaultLibraryView(), libraryId: 1, unsorted: true }
    assert.equal(tabTitle(tab, library.tabTitleOf), '电影：未整理')
    // 按维度看未整理：带上维度名
    tab.library = { ...defaultLibraryView(), libraryId: 1, unsorted: true, facetId: 10 }
    assert.equal(tabTitle(tab, library.tabTitleOf), '电影：未整理·导演')
    tab.library = { ...defaultLibraryView(), libraryId: 1 }
    assert.equal(tabTitle(tab, library.tabTitleOf), '电影')
    // 库还没到或已经不在：媒体库与工作区无关，不退回工作区的目录式标题
    tab.library = { ...defaultLibraryView(), libraryId: 99 }
    assert.equal(tabTitle(tab, library.tabTitleOf), '媒体库')

    const page = { libraryId: 1, facetId: 30, valueId: 31, conds: [11], unsorted: false }
    assert.equal(isTagLitInLibrary(page, 31), true)
    assert.equal(isTagLitInLibrary(page, 11), true)
    assert.equal(isTagLitInLibrary(page, 30), false)
    assert.equal(isTagLitInLibrary({ ...page, valueId: null, conds: [] }, 30), true)
  })

  await test('library view is entered from the sidebar and left by clicking a workspace', async () => {
    const { store, app, tags, tab, queries } = setup()
    tab.browseMode = 'explorer'; tab.returnMode = 'all'
    tab.currentFolderPath = 'A/sub'; tab.folderByWorkspace = { A: 'A/sub', B: 'B/old' }
    app.workspaces = ['A', 'B']
    // 侧栏点库：记下原来的浏览模式，切到媒体库视角
    await store.openLibrary(1)
    assert.equal(tab.browseMode, 'library'); assert.equal(tab.returnMode, 'explorer')
    // 全局视图里同样能进，媒体库与工作区无关
    tab.isGlobalView = true
    await store.search()
    assert.deepEqual(queries.at(-1).roots, ['A/movies'])
    assert.equal(store.libraryOf(tab).id, 1)
    assert.equal(store.tagRootOf(tab), undefined)

    // 点侧栏的工作区 B：原地回到工作区视角，浏览模式恢复成 explorer，层级回到记着的那一层
    const tagRoots = []
    tags.ensureLoaded = async root => { tagRoots.push(root); tags.loadedRoot = root ?? '' }
    folderApi.getContents = async path => { queries.push({ folder: path }); return { files: [], dirs: [], total: 0, has_more: false } }
    store.selectFile(1)
    await store.leaveLibrary('B', false)
    assert.equal(tab.browseMode, 'explorer')
    assert.equal(tab.workspace, 'B'); assert.equal(tab.isGlobalView, false)
    assert.equal(tab.currentFolderPath, 'B/old')
    assert.equal(app.activeWorkspace, 'B'); assert.equal(app.isGlobalView, false)
    assert.deepEqual(tagRoots, ['B'])
    assert.equal(store.selectedCount, 0)
    // 媒体库的范围与条件不带回工作区
    assert.equal(tab.searchQuery.tag_groups, undefined)
    assert.equal(store.isSwitchingTab, false)
    // 不在媒体库里时什么都不做
    await store.leaveLibrary('A', false)
    assert.equal(tab.workspace, 'B')

    // 新标签页沿用当前视角：从媒体库标签页开出的新标签页也停在这个库
    await store.openLibrary(1)
    store.switchTab = async () => {}
    const id = await store.addTab()
    const created = store.tabList.find(item => item.id === id)
    assert.equal(created.browseMode, 'library'); assert.equal(created.library.libraryId, 1)
    assert.equal(created.returnMode, 'explorer')
    await flush()
  })

  // 「剧集」库：与「电影」并列的第二个库，用来验证固定的标签页换库、换工作区时另开标签页
  const SECOND_LIBRARY = { ...LIBRARY, id: 2, name: '剧集', roots: ['B/series'], facet_ids: [30] }

  await test('UI-04: a pinned tab keeps its place when another library or workspace is picked', async () => {
    const { store, app, library, tab, queries } = setup()
    app.workspaces = ['A', 'B']
    library.libraries = [...library.libraries, { ...SECOND_LIBRARY, roots: [...SECOND_LIBRARY.roots], facet_ids: [...SECOND_LIBRARY.facet_ids] }]
    const previousGetContents = folderApi.getContents
    // 切换标签页会按标签页所在的范围重取标签树：两棵树都给同一份
    tagApi.getAll = async () => TAGS.map(tag => ({ ...tag }))
    folderApi.getContents = async path => { queries.push({ folder: path }); return { files: [], dirs: [], total: 0, has_more: false } }
    try {
      // 固定的工作区标签页（资源管理器，停在 A/sub）
      tab.browseMode = 'explorer'; tab.returnMode = 'explorer'
      tab.currentFolderPath = 'A/sub'; tab.library = defaultLibraryView(); tab.loaded = true
      store.setTabPinned(tab.id, true)

      // 点侧栏的库：固定页不动，另开一个停在这个库的标签页；离开后回哪、回成什么浏览模式都随固定页
      await store.openLibrary(1)
      assert.equal(tab.browseMode, 'explorer'); assert.equal(tab.currentFolderPath, 'A/sub')
      assert.equal(tab.library.libraryId, null); assert.equal(tab.pinned, true)
      assert.equal(store.tabList.length, 2)
      const libraryTab = store.activeTab
      assert.notEqual(libraryTab.id, tab.id)
      assert.equal(libraryTab.browseMode, 'library'); assert.equal(libraryTab.library.libraryId, 1)
      assert.equal(libraryTab.pinned, false)
      assert.equal(libraryTab.returnMode, 'explorer'); assert.equal(libraryTab.workspace, 'A')
      assert.deepEqual(queries.at(-1).roots, ['A/movies'])
      assert.equal(store.isSwitchingTab, false)

      // 没固定的媒体库标签页换库：照旧原地替换
      await store.openLibrary(2)
      assert.equal(store.tabList.length, 2); assert.equal(store.activeTabId, libraryTab.id)
      assert.equal(libraryTab.library.libraryId, 2)
      assert.deepEqual(queries.at(-1).roots, ['B/series'])

      // 回到固定页再点「剧集」：已经有停在这个库的标签页，切过去，不新建
      await store.switchTab(tab.id)
      await store.openLibrary(2)
      assert.equal(store.tabList.length, 2); assert.equal(store.activeTabId, libraryTab.id)
      assert.equal(tab.browseMode, 'explorer'); assert.equal(tab.currentFolderPath, 'A/sub')

      // 固定媒体库标签页：库内导航、再点同一个库都在原地
      store.setTabPinned(libraryTab.id, true)
      await store.setLibraryView({ facetId: 30 })
      assert.equal(store.activeTabId, libraryTab.id); assert.equal(libraryTab.library.facetId, 30)
      await store.openLibrary(2)
      assert.equal(store.activeTabId, libraryTab.id); assert.equal(store.tabList.length, 2)
      assert.deepEqual(plain(libraryTab.library), { ...defaultLibraryView(), libraryId: 2 })
      // 点另一个库：另开标签页
      await store.openLibrary(1)
      assert.equal(store.tabList.length, 3)
      assert.equal(libraryTab.library.libraryId, 2); assert.equal(libraryTab.pinned, true)
      assert.equal(store.activeTab.library.libraryId, 1); assert.equal(store.activeTab.browseMode, 'library')
      assert.equal(store.activeTab.returnMode, 'explorer')

      // 点侧栏的工作区 B：固定页留在库里，另开 B 的工作区标签页（浏览模式是固定页进库之前的那一种）
      await store.switchTab(libraryTab.id)
      await store.leaveLibrary('B', false)
      assert.equal(libraryTab.browseMode, 'library'); assert.equal(libraryTab.workspace, 'A')
      assert.equal(libraryTab.library.libraryId, 2)
      assert.equal(store.tabList.length, 4)
      const workspaceTab = store.activeTab
      assert.equal(workspaceTab.browseMode, 'explorer'); assert.equal(workspaceTab.pinned, false)
      assert.equal(workspaceTab.workspace, 'B'); assert.equal(workspaceTab.isGlobalView, false)
      assert.equal(workspaceTab.currentFolderPath, 'B')
      assert.equal(app.activeWorkspace, 'B'); assert.equal(store.isSwitchingTab, false)
      // 再点一次 B：切到刚才那个标签页
      await store.switchTab(libraryTab.id)
      await store.leaveLibrary('B', false)
      assert.equal(store.activeTabId, workspaceTab.id); assert.equal(store.tabList.length, 4)

      // appStore 的工作区被别处换掉（在媒体库里添加工作区）：固定的媒体库标签页只换「离开后回哪」
      await store.switchTab(libraryTab.id)
      // （不算「固定在某个工作区」：标签面板照常按新工作区处理）
      assert.equal(store.pinnedTabStays('B', false), false)
      store.followAppWorkspace('B', false)
      assert.equal(store.activeTabId, libraryTab.id); assert.equal(store.tabList.length, 4)
      assert.equal(libraryTab.workspace, 'B'); assert.equal(libraryTab.browseMode, 'library')
      assert.equal(libraryTab.library.libraryId, 2); assert.equal(libraryTab.pinned, true)

      // 固定的那个库被删了：落到第一个库，固定失去意义，一并取消
      library.libraries = library.libraries.filter(item => item.id !== 2)
      await store.search()
      assert.equal(libraryTab.library.libraryId, 1); assert.equal(libraryTab.pinned, false)
      await flush()
    } finally {
      tagApi.getAll = async () => []
      folderApi.getContents = previousGetContents
    }
  })

  await test('UI-04: at the tab limit a pinned tab is neither replaced nor left out of sync', async () => {
    const { store, app, tags, library, tab } = setup()
    app.workspaces = ['A', 'B']
    library.libraries = [...library.libraries, { ...SECOND_LIBRARY, roots: [...SECOND_LIBRARY.roots], facet_ids: [...SECOND_LIBRARY.facet_ids] }]
    tagApi.getAll = async () => TAGS.map(tag => ({ ...tag }))
    try {
      tab.browseMode = 'all'; tab.returnMode = 'all'; tab.currentFolderPath = 'A'; tab.loaded = true
      tab.library = defaultLibraryView()
      // 固定页上选着普通标签「收藏」
      tab.searchQuery = { tags: [40] }
      store.setTabPinned(tab.id, true)
      // 凑满标签页：其余都停在工作区 A，没有可以切过去的
      while (store.tabOrder.length < MAX_TABS) {
        const extra = createTab({ workspace: 'A', browseMode: 'all', currentFolderPath: 'A' })
        store.tabs.set(extra.id, extra); store.tabOrder.push(extra.id)
      }
      const hits = store.tabLimitHits

      // 点媒体库：开不出新标签页，固定页原样不动，只记一次「满了」
      await store.openLibrary(2)
      assert.equal(store.tabList.length, MAX_TABS); assert.equal(store.activeTabId, tab.id)
      assert.equal(tab.browseMode, 'all'); assert.equal(tab.library.libraryId, null)
      assert.equal(store.tabLimitHits, hits + 1)

      // 添加工作区：appStore 已被换成 B，固定页不跟过去，于是把 appStore、标签树与标签选择换回固定页的
      // （标签面板见到 pinnedTabStays 为真就不清它的标签选择；这里只把面板上的选中态弄丢，看它能不能按标签页恢复）
      app.switchWorkspace('B'); tags.selectedTagIds = new Set()
      assert.equal(store.pinnedTabStays('B', false), true)
      store.followAppWorkspace('B', false)
      await flush()
      assert.equal(store.tabList.length, MAX_TABS); assert.equal(store.activeTabId, tab.id)
      assert.equal(tab.workspace, 'A'); assert.equal(tab.pinned, true)
      assert.equal(app.activeWorkspace, 'A'); assert.equal(app.isGlobalView, false)
      assert.equal(tags.loadedRoot, 'A'); assert.deepEqual([...tags.selectedTagIds], [40])
      assert.deepEqual([...tab.searchQuery.tags], [40])
      assert.equal(store.isSwitchingTab, false)
      assert.equal(store.tabLimitHits, hits + 2)

      // 没固定的标签页不受上限影响：原地进库
      store.setTabPinned(tab.id, false)
      await store.openLibrary(2)
      assert.equal(store.tabList.length, MAX_TABS); assert.equal(store.activeTabId, tab.id)
      assert.equal(tab.browseMode, 'library'); assert.equal(tab.library.libraryId, 2)
      assert.equal(store.tabLimitHits, hits + 2)
      await flush()
    } finally {
      tagApi.getAll = async () => []
    }
  })

  await test('removing a workspace keeps library tabs and only moves their way back', async () => {
    const { store, app, tab } = setup()
    tab.workspace = 'B'
    app.workspaces = ['A']; app.activeWorkspace = 'A'
    await store.closeWorkspaceTabs('B')
    assert.equal(store.tabList.length, 1)
    assert.equal(tab.browseMode, 'library'); assert.equal(tab.library.libraryId, 1)
    assert.equal(tab.workspace, 'A')
    tab.workspace = 'gone'
    await store.pruneInvalidTabs(['A'])
    assert.equal(tab.browseMode, 'library'); assert.equal(tab.workspace, 'A')
  })

  await test('library list follows scope changes pushed by the backend', async () => {
    const { store, library, queries } = setup()
    await store.search()
    // 后端把范围目录改写到了新位置（目录在应用里被移动）
    const served = roots => [{ ...LIBRARY, roots, facet_ids: [...LIBRARY.facet_ids] }]
    let lists = 0
    libraryApi.list = async () => { lists++; return served(['A/films']) }
    const revision = library.revision, count = queries.length
    await library.refreshLibraries(); await flush()
    assert.equal(lists, 1)
    assert.deepEqual([...library.libraries[0].roots], ['A/films'])
    // 墙与计数过期，停在这个库里的标签页按新范围重载一次
    assert.equal(library.revision, revision + 1)
    assert.equal(queries.length, count + 1)
    assert.deepEqual(queries.at(-1).roots, ['A/films'])
    // 清单没变（重连时的兜底重取）：不再重载
    await library.refreshLibraries(); await flush()
    assert.equal(lists, 2)
    assert.equal(library.revision, revision + 1); assert.equal(queries.length, count + 1)

    // 请求失败：清单保持原样，不触发文件查询
    const previousError = console.error
    libraryApi.list = async () => { throw new Error('offline') }
    try { console.error = () => {}; await library.refreshLibraries(); await flush() }
    finally { console.error = previousError }
    assert.deepEqual([...library.libraries[0].roots], ['A/films'])
    assert.equal(library.revision, revision + 1); assert.equal(queries.length, count + 1)

    // 接连两次推送、后发起的请求先回来：清单以后发起的那次为准，标签页只重载一次
    const pending = []
    libraryApi.list = () => new Promise(resolve => { pending.push(resolve) })
    const both = [library.refreshLibraries(), library.refreshLibraries()]
    pending[1](served(['A/new'])); await flush()
    pending[0](served(['A/old'])); await flush()
    await Promise.all(both); await flush()
    assert.deepEqual([...library.libraries[0].roots], ['A/new'])
    assert.equal(library.revision, revision + 2); assert.equal(queries.length, count + 2)
    assert.deepEqual(queries.at(-1).roots, ['A/new'])

    // 清单还没取到：什么都不做，也不顶掉在途的首次加载
    setActivePinia(createPinia())
    const fresh = useLibraryStore()
    let calls = 0, finish
    libraryApi.list = () => { calls++; return new Promise(resolve => { finish = () => resolve(served(['A/movies'])) }) }
    await fresh.refreshLibraries()
    assert.equal(calls, 0)
    const first = fresh.loadLibraries()
    await fresh.refreshLibraries()
    assert.equal(calls, 1)
    finish(); await first
    assert.deepEqual(fresh.libraries.map(item => [...item.roots]), [['A/movies']])
    libraryApi.list = async () => [LIBRARY]
  })

  // ── 设置弹窗 ──

  // 直接运行 SFC 的 setup，拿到它的状态与函数；SSR 上下文里不挂载界面。
  // props 原样交给组件（要让组件跟着数据变，就传 store 里的响应式对象），发出的事件记在 emitted 里
  const setupActions = async (path, props = {}) => {
    const { default: component } = await server.ssrLoadModule(path)
    const app = createSSRApp({}); app.provide(ssrContextKey, { modules: new Set() })
    const scope = effectScope(), previousWarn = console.warn
    const emitted = []
    const context = { expose() {}, emit: (...args) => { emitted.push(args) } }
    let state
    try { console.warn = () => {}; state = app.runWithContext(() => scope.run(() => component.setup(props, context))) }
    finally { console.warn = previousWarn }
    return { state, emitted, stop: () => scope.stop() }
  }
  const emptyTree = { root_path: 'A', folders: [], total_folders: 0, root_file_count: 0 }

  await test('TASK-035: dialog validates, builds new facets on save and keeps the chosen order', async () => {
    const { store, library } = setup()
    store.activeTab.browseMode = 'all'
    folderApi.getTree = async () => ({
      ...emptyTree,
      folders: [{ name: 'movies', path: 'A/movies', file_count: 3, children: [], is_expanded: false }],
      total_folders: 1,
    })
    const createdTags = []
    tagApi.create = async body => {
      createdTags.push(body)
      return { id: 50 + createdTags.length - 1, file_count: 0, created_at: '', ...body, parent_id: body.parent_id ?? null }
    }
    let createBody
    libraryApi.create = async body => { createBody = body; return { id: 9, position: 1, icon: null, ...body } }
    library.openDialog()
    const { state, stop } = await setupActions('/src/components/library/LibraryDialog.vue')
    try {
      // 新建时默认选上当前所在的工作区
      assert.deepEqual([...state.draft.roots], ['A'])
      await state.save(); assert.match(state.error.value, /起个名字/)
      state.draft.name = '电影'; await state.save(); assert.match(state.error.value, /已经有叫“电影”的媒体库/)
      state.draft.name = '老电影'; await state.save(); assert.match(state.error.value, /至少选一个浏览维度/)
      // 选上已有的「演员」，再新起一个维度「出品方」：新建维度不再选人物或分类，一律建成分类
      state.toggleFacet(20)
      assert.equal(state.newFacetKind, undefined)
      state.newFacetName.value = '出品方'; state.addPendingFacet()
      assert.equal(state.draft.facets.length, 2)
      assert.equal(state.candidates.value.find(item => item.key === state.draft.facets.at(-1)).kind, 'category')
      // 与普通的顶级标签同名：不在同一层再建一个，提示去标签面板设为维度（右键菜单只剩「设为浏览维度」）
      state.newFacetName.value = '收藏'; state.addPendingFacet()
      assert.match(state.error.value, /右键/)
      assert.match(state.error.value, /设为浏览维度/)
      assert.doesNotMatch(state.error.value, /人物维度|分类维度/)
      assert.equal(state.draft.facets.length, 2)
      state.moveFacet(1, -1)
      state.draft.roots = []
      await state.save(); assert.match(state.error.value, /至少选一个范围/)
      // 范围可以来自不同的工作区；被别的已选目录包住的，勾选时立即收拢成外层的
      state.handleRootsChange(['A/movies/华语'])
      assert.deepEqual([...state.draft.roots], ['A/movies/华语'])
      assert.equal(state.draft.name, '华语')
      // 自动起名看的是收拢后的结果：父目录包住了子目录，只剩一个范围
      state.handleRootsChange(['A/movies/华语', 'A/movies'])
      assert.deepEqual([...state.draft.roots], ['A/movies'])
      assert.equal(state.draft.name, 'movies')
      state.handleRootsChange(['A/movies', 'B', 'A/movies/华语'])
      assert.deepEqual([...state.draft.roots], ['A/movies', 'B'])
      assert.equal(state.draft.name, '')
      state.draft.name = '老电影'
      assert.equal(createdTags.length, 0)
      await state.save()
      assert.equal(state.error.value, '')
      assert.equal(createdTags.length, 1)
      assert.equal(createdTags[0].name, '出品方'); assert.equal(createdTags[0].facet_kind, 'category')
      // 维度一律显示统一的维度图标：新建时不写图标
      assert.equal(createdTags[0].icon, undefined)
      assert.equal(createdTags[0].parent_id, null)
      // 维度是全局标签：不带工作区
      assert.equal(createdTags[0].workspace, undefined)
      assert.deepEqual(createBody.facet_ids, [50, 20])
      assert.deepEqual(createBody.roots, ['A/movies', 'B'])
      assert.equal(createBody.workspace, undefined); assert.equal(createBody.root_path, undefined)
      assert.deepEqual(createBody.media_types, ['video']); assert.equal(createBody.card_style, 'poster')
      assert.equal(library.dialog.open, false)
      assert.equal(store.activeTab.browseMode, 'library'); assert.equal(store.activeTab.library.libraryId, 9)
      assert.equal(store.activeTab.returnMode, 'all')
      await flush()
    } finally { stop() }
  })

  await test('TASK-035: a failed save does not create the new facet twice', async () => {
    const { store, library } = setup()
    store.activeTab.browseMode = 'all'
    folderApi.getTree = async () => emptyTree
    const createdTags = []
    tagApi.create = async body => { createdTags.push(body); return { id: 60, file_count: 0, created_at: '', ...body } }
    let attempts = 0
    libraryApi.create = async body => {
      attempts++
      if (attempts === 1) throw { response: { status: 409, data: { detail: '已存在同名媒体库' } } }
      return { id: 9, position: 1, icon: null, ...body }
    }
    library.openDialog()
    const { state, stop } = await setupActions('/src/components/library/LibraryDialog.vue')
    try {
      state.draft.name = '剧集'
      state.newFacetName.value = '主演'; state.addPendingFacet()
      await state.save()
      assert.equal(state.error.value, '已存在同名媒体库')
      assert.equal(library.dialog.open, true)
      await state.save()
      assert.equal(createdTags.length, 1)
      // 以前新建维度默认是人物：现在一律建成分类维度
      assert.equal(createdTags[0].facet_kind, 'category'); assert.equal(createdTags[0].icon, undefined)
      assert.equal(attempts, 2)
      assert.equal(library.dialog.open, false)
      await flush()
    } finally { stop() }
  })

  await test('TASK-035: settings keep facets until the tag tree arrives, and delete drops the entry', async () => {
    const { store, tags, library } = setup()
    store.activeTab.browseMode = 'all'
    // 维度是全局标签，任何一棵标签树里都有；只有还一棵都没到时才等
    tags.loadedRoot = null
    let ensured = 0
    tags.ensureLoaded = async () => { ensured++ }
    folderApi.getTree = async () => emptyTree
    let updateBody, removed
    libraryApi.update = async (id, body) => { updateBody = body; return { ...LIBRARY, ...body } }
    libraryApi.remove = async id => { removed = id; return { success: true, deleted_facet_ids: [], deleted_tag_ids: [] } }
    library.openDialog(1)
    const { state, stop } = await setupActions('/src/components/library/LibraryDialog.vue')
    try {
      assert.equal(ensured, 1)
      assert.deepEqual([...state.draft.facets], [30, 10, 20])
      assert.equal(state.draft.name, '电影'); assert.deepEqual([...state.draft.roots], ['A/movies'])
      state.draft.card = 'frame'
      await state.save()
      assert.deepEqual(updateBody.facet_ids, [30, 10, 20]); assert.equal(updateBody.card_style, 'frame')
      assert.deepEqual(updateBody.roots, ['A/movies'])
      assert.equal(library.dialog.open, false)

      library.openDialog(1); await nextTick()
      state.confirmingDelete.value = true
      await state.removeLibrary()
      assert.equal(removed, 1)
      assert.equal(library.allLibraries.length, 0)
      assert.equal(library.dialog.open, false)
      await flush()
    } finally { stop() }
  })

  await test('a library whose scope is gone shows the re-pick prompt', async () => {
    const { store, library, queries } = setup()
    // 范围目录在应用里被删光了：库还在，范围为空
    library.libraries[0].roots = []
    await store.search()
    // 空范围原样发给后端（后端当作「没有文件」），不能变成 undefined 而放开范围
    assert.deepEqual(queries.at(-1).roots, [])
    libraryApi.summary = async () => ({ total: 0, unsorted: 0, facets: {} })
    libraryApi.wall = async () => ({ library_id: 1, facet_id: 30, total: 0, values: [] })
    const LIBRARY_VIEW = '/src/components/library/LibraryView.vue'
    // 渲染出来的是引导而不是维度条：停在全部、取值墙、未整理上都一样
    const { default: component } = await server.ssrLoadModule(LIBRARY_VIEW)
    const render = async () => {
      const ssrApp = createSSRApp(component).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      return renderToString(ssrApp)
    }
    for (const view of [{}, { facetId: 30 }, { unsorted: true }]) {
      store.activeTab.library = { ...defaultLibraryView(), libraryId: 1, ...view }
      const markup = await render()
      assert.match(markup, /这个媒体库没有范围目录了/)
      assert.match(markup, /选择范围/)
      assert.doesNotMatch(markup, /library-facet-rail|library-value-wall|library-files|还没有媒体库/)
    }
    const { state, stop } = await setupActions(LIBRARY_VIEW)
    try {
      // 维度条、取值墙和文件区整块换成「选择范围」的引导
      assert.equal(state.noScope.value, true)
      // 在设置里重新选了范围：回到正常的媒体库视图
      library.libraries[0].roots = ['A/movies']
      assert.equal(state.noScope.value, false)
      await flush()
    } finally { stop() }
  })

  // ── 侧栏折叠或窗口很窄时的图标形态 ──

  const SIDEBAR_PANEL = '/src/components/library/LibrarySidebarPanel.vue'

  await test('collapsed sidebar keeps a way into each library and back to the workspace', async () => {
    const { store, app, tags, library, tab, queries } = setup()
    tab.browseMode = 'all'; tab.returnMode = 'all'
    app.workspaces = ['A', 'B']
    tags.ensureLoaded = async root => { tags.loadedRoot = root ?? '' }
    const { state, stop } = await setupActions(SIDEBAR_PANEL, { collapsed: true })
    try {
      // 工作区视角：工作区图标表示「现在在这」，没有哪个库高亮
      assert.equal(state.libraries.value.length, 1)
      assert.equal(state.inLibrary.value, false); assert.equal(state.activeId.value, null)
      assert.equal(state.railEmpty.value, false)
      assert.equal(state.homeLabel.value, '工作区 · A')
      assert.deepEqual(state.home.value, { workspace: 'A', isGlobalView: false })
      // 这时点工作区图标没有动作：图标常驻是为了进出时不移位，不该因此多出一次加载
      const before = queries.length
      await state.backToWorkspace()
      assert.equal(queries.length, before)
      assert.equal(tab.browseMode, 'all'); assert.equal(store.isSwitchingTab, false)

      // 点库图标进入：该库高亮，工作区图标的提示换成「回到……」
      await store.openLibrary(1)
      assert.equal(state.activeId.value, 1); assert.equal(state.inLibrary.value, true)
      assert.equal(state.homeLabel.value, '回到工作区 · A')
      // 点工作区图标：回到进来之前的工作区，浏览模式恢复
      await state.backToWorkspace()
      assert.equal(tab.browseMode, 'all'); assert.equal(tab.workspace, 'A')
      assert.equal(app.activeWorkspace, 'A'); assert.equal(store.isSwitchingTab, false)
      assert.equal(state.homeLabel.value, '工作区 · A')

      // 从全局视图进来的，回到全局视图
      tab.isGlobalView = true; app.isGlobalView = true
      await store.openLibrary(1)
      assert.equal(state.homeLabel.value, '回到全局视图')
      assert.deepEqual(state.home.value, { workspace: '', isGlobalView: true })
      await state.backToWorkspace()
      assert.equal(tab.isGlobalView, true); assert.equal(app.isGlobalView, true)
      assert.equal(tab.browseMode, 'all')
      assert.equal(state.homeLabel.value, '全局视图')

      // 标签页记着的工作区已经被移除：退到当前活动的工作区
      tab.isGlobalView = false; app.isGlobalView = false; tab.workspace = 'gone'
      await store.openLibrary(1)
      assert.equal(state.homeLabel.value, '回到工作区 · A')
      await state.backToWorkspace()
      assert.equal(tab.workspace, 'A'); assert.equal(tab.browseMode, 'all')

      // 没有库、也不在媒体库视角：图标形态整块不占位
      library.libraries = []
      assert.equal(state.railEmpty.value, true)
      // 库被删光了但人还停在媒体库视角：留着工作区图标，保证能回去
      tab.browseMode = 'library'
      assert.equal(state.railEmpty.value, false)
      assert.equal(state.inLibrary.value, true)
      await flush()
    } finally { stop() }

    // 展开形态不受影响：没有库时照常显示「新建媒体库」
    tab.browseMode = 'all'
    const expanded = await setupActions(SIDEBAR_PANEL)
    try { assert.equal(expanded.state.railEmpty.value, false) } finally { expanded.stop() }
  })

  await test('collapsed sidebar renders labelled icons without the settings and add entries', async () => {
    const { app, tab } = setup()
    app.workspaces = ['A', 'B']
    const { default: component } = await server.ssrLoadModule(SIDEBAR_PANEL)
    const render = async props => {
      const ssrApp = createSSRApp(component, props).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      return renderToString(ssrApp)
    }
    const buttonOf = (markup, label) => markup.match(new RegExp(`<button[^>]*aria-label="${label}"[^>]*>`))?.[0] ?? ''

    // 停在「电影」库里：库图标是当前项，工作区图标是出口
    let markup = await render({ collapsed: true })
    assert.match(markup, /class="library-rail"/)
    assert.match(markup, /role="group" aria-label="媒体库"/)
    assert.match(buttonOf(markup, '媒体库 · 电影'), /aria-current="page"/)
    assert.notEqual(buttonOf(markup, '回到工作区 · A'), '')
    assert.doesNotMatch(buttonOf(markup, '回到工作区 · A'), /aria-current/)
    assert.doesNotMatch(markup, /新建媒体库|媒体库设置|library-list/)

    // 工作区视角：工作区图标是当前项，库图标都不高亮
    tab.browseMode = 'all'
    markup = await render({ collapsed: true })
    assert.match(buttonOf(markup, '工作区 · A'), /aria-current="page"/)
    assert.notEqual(buttonOf(markup, '媒体库 · 电影'), '')
    assert.doesNotMatch(buttonOf(markup, '媒体库 · 电影'), /aria-current/)

    // 展开形态还是原来的清单
    markup = await render({ collapsed: false })
    assert.match(markup, /新建媒体库/); assert.match(markup, /媒体库设置/)
    assert.doesNotMatch(markup, /class="library-rail"/)
  })

  // ── 浏览标签页栏：固定标志与右键菜单 ──

  await test('UI-04 / CTX-05: the pin mark, the missing close button and the menu wording', async () => {
    const TABS_BAR = '/src/components/BrowserTabsBar.vue'
    const { store, tab } = setup()
    // 一个固定的媒体库标签页、一个没固定的工作区标签页
    const other = createTab({ workspace: 'A', browseMode: 'all', currentFolderPath: 'A' })
    store.tabs.set(other.id, other); store.tabOrder.push(other.id)
    store.setTabPinned(tab.id, true)

    const { default: component } = await server.ssrLoadModule(TABS_BAR)
    const render = async () => {
      const ssrApp = createSSRApp(component).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      return renderToString(ssrApp)
    }
    const count = (markup, pattern) => (markup.match(pattern) ?? []).length
    let markup = await render()
    // 只有固定的那个带图钉、不带关闭按钮
    assert.equal(count(markup, /class="tab-pin"/g), 1)
    assert.equal(count(markup, /role="img" aria-label="已固定"/g), 1)
    assert.equal(count(markup, /tab-close-btn/g), 1)
    const pinnedMarkup = markup.slice(markup.indexOf(`data-tab-id="${tab.id}"`), markup.indexOf(`data-tab-id="${other.id}"`))
    assert.match(pinnedMarkup, /class="tab-pin"/); assert.doesNotMatch(pinnedMarkup, /tab-close-btn/)
    assert.match(markup, /class="[^"]*\btab-item\b[^"]*\bpinned\b/)
    // 图钉是角标，不替换浏览模式图标
    assert.equal(count(markup, /class="[^"]*\btab-icon\b/g), 2)
    // 取消固定后一切照旧
    store.setTabPinned(tab.id, false)
    markup = await render()
    assert.equal(count(markup, /class="tab-pin"/g), 0); assert.equal(count(markup, /tab-close-btn/g), 2)

    const { state, stop } = await setupActions(TABS_BAR)
    try {
      // 菜单对被右键的那个标签页生效，不看当前标签页
      state.menuTabId.value = other.id
      assert.equal(state.canCloseMenuTab.value, true)
      state.tabMenuVisible.value = true
      state.toggleMenuTabPinned()
      assert.equal(store.tabs.get(other.id).pinned, true); assert.equal(tab.pinned, false)
      assert.equal(state.tabMenuVisible.value, false)
      // 固定的不能从菜单关；点了也不关
      assert.equal(state.canCloseMenuTab.value, false)
      state.handleClose(other.id); await flush()
      assert.equal(store.tabList.length, 2)
      state.toggleMenuTabPinned()
      assert.equal(store.tabs.get(other.id).pinned, false); assert.equal(state.canCloseMenuTab.value, true)
      // 从菜单关闭
      state.tabMenuVisible.value = true
      state.closeMenuTab(); await flush()
      assert.equal(state.tabMenuVisible.value, false)
      assert.deepEqual(store.tabList.map(item => item.id), [tab.id])
      // 菜单开着时标签页没了：两项都不动作；只剩一个标签页时不能关
      assert.equal(state.menuTab.value, undefined); assert.equal(state.canCloseMenuTab.value, false)
      state.toggleMenuTabPinned(); state.closeMenuTab(); await flush()
      assert.equal(store.tabList.length, 1); assert.equal(tab.pinned, false)
      state.menuTabId.value = tab.id
      assert.equal(state.canCloseMenuTab.value, false)

      // 重命名：只改被右键的那个标签页，不动媒体库；原样保存不算改名，留空恢复按位置显示
      const markupOf = async () => (await render()).match(/class="tab-name"[^>]*>([^<]*)</)[1]
      const auto = await markupOf()
      await state.renameMenuTab()
      assert.equal(state.renamingTabId.value, tab.id); assert.equal(state.renameText.value, auto)
      state.commitRename()
      assert.equal(tab.customTitle, ''); assert.equal(state.renamingTabId.value, '')
      const key = (name, isComposing = false) => ({ key: name, isComposing, preventDefault() {} })
      await state.renameMenuTab(); state.renameText.value = '周末看'
      await state.handleRenameKey(key('Enter', true))
      assert.equal(state.renamingTabId.value, tab.id)
      await state.handleRenameKey(key('Enter'))
      assert.equal(state.renamingTabId.value, ''); assert.equal(await markupOf(), '周末看')
      assert.equal(useLibraryStore().libraries[0].name, '电影')
      // 提示仍是实际位置
      assert.ok(state.tabTooltip(tab).startsWith(`媒体库 · ${auto}`))
      // Esc 放弃，随后的失焦不会再保存
      await state.renameMenuTab(); state.renameText.value = '不要了'
      await state.handleRenameKey(key('Escape')); state.commitRename()
      assert.equal(tab.customTitle, '周末看')
      await state.renameMenuTab(); state.renameText.value = ' '; state.commitRename()
      assert.equal(await markupOf(), auto)

      // 固定页要另开标签页却满了：store 只计数，标签栏给出提示；带 grouping，与别处的同文案提示合并
      messages.length = 0
      store.tabLimitHits++; await nextTick()
      assert.equal(messages.length, 1)
      assert.equal(messages[0][0], 'warning')
      assert.deepEqual(messages[0][1], { message: `标签页数量已达上限（${MAX_TABS} 个），请先关闭部分标签页`, grouping: true })
      await flush()
    } finally { stop() }

    const { readFile } = await import('node:fs/promises')
    const source = await readFile(new URL('../src/components/BrowserTabsBar.vue', import.meta.url), 'utf8')
    const menu = source.slice(source.indexOf(':virtual-ref="tabMenuTrigger"'), source.indexOf('</el-popover>'))
    // 注册表按整行匹配这个锚点（CTX-05）
    assert.match(source, /^\s*:virtual-ref="tabMenuTrigger"\s*$/m)
    assert.match(menu, /\{\{ menuTab\?\.pinned \? '取消固定' : '固定' \}\}/)
    assert.match(menu, /<span>重命名<\/span>/)
    assert.match(menu, /<span>关闭<\/span>/)
    assert.match(menu, /:class="\{ disabled: !canCloseMenuTab \}"/)
    // 右键只开菜单、不切换标签页；固定的不渲染关闭按钮
    assert.match(source, /@contextmenu\.prevent="openTabMenu\(tab, \$event\)"/)
    assert.match(source, /v-if="fileStore\.tabList\.length > 1 && !tab\.pinned"/)
    // 图钉的倾斜画在 path 里，不靠 CSS 旋转（转出盒子会探出标签的圆角）
    const pin = await readFile(new URL('../src/components/PinIcon.vue', import.meta.url), 'utf8')
    assert.match(pin, /viewBox="0 0 16 16"/); assert.match(pin, /fill="currentColor"/)
    assert.doesNotMatch(pin, /rotate\(|transform/)
    const pinStyle = source.slice(source.indexOf('.tab-pin {'), source.indexOf('}', source.indexOf('.tab-pin {')))
    assert.match(pinStyle, /position: absolute/); assert.match(pinStyle, /pointer-events: none/)
    assert.doesNotMatch(pinStyle, /transform|rotate/)
  })

  // ── 年份校验与取值候选（纯函数） ──

  await test('TASK-050: parseMediaYear checks the range', async () => {
    assert.deepEqual(parseMediaYear('  '), { year: null, error: '' })
    assert.deepEqual(parseMediaYear(' 1994 '), { year: 1994, error: '' })
    assert.deepEqual(parseMediaYear('1800'), { year: 1800, error: '' })
    assert.deepEqual(parseMediaYear('2200'), { year: 2200, error: '' })
    for (const text of ['94', '19a4', '19940']) assert.match(parseMediaYear(text).error, /四位数字/, text)
    for (const text of ['1799', '2201']) {
      assert.match(parseMediaYear(text).error, /1800 到 2200/, text)
      assert.equal(parseMediaYear(text).year, null)
    }
  })

  await test('TASK-041: value options put exact and prefix matches first and offer "new" only for a free name', async () => {
    const values = [
      { id: 1, name: '张艺谋', file_count: 5 },
      { id: 2, name: '张国荣', file_count: 9 },
      { id: 3, name: '巩俐', file_count: 2 },
      { id: 4, name: '小张', file_count: 20 },
      { id: 5, name: 'Tom Hanks', file_count: 1 },
    ]
    const names = result => result.options.map(option => (option.tag ? option.name : `+${option.name}`))
    // 没输入：按挂的文件数排，不出现「新建」
    assert.deepEqual(names(buildValueOptions(values, '', { allowCreate: true })), ['小张', '张国荣', '张艺谋', '巩俐', 'Tom Hanks'])
    // 以输入开头的排在只是包含它的前面；「新建」放最后
    assert.deepEqual(names(buildValueOptions(values, ' 张 ', { allowCreate: true })), ['张国荣', '张艺谋', '小张', '+张'])
    // 名字已经有了：不再给「新建」
    assert.deepEqual(names(buildValueOptions(values, '巩俐', { allowCreate: true })), ['巩俐'])
    // 已经加过的不列出来，并说明是「加过了」而不是「没有这个名字」
    const added = buildValueOptions(values, '巩俐', { allowCreate: true, exclude: new Set([3]) })
    assert.deepEqual(names(added), []); assert.equal(added.alreadyAdded.id, 3)
    // 后端按名字精确匹配：大小写不同算另一个名字，已有的排前面，新建的排最后
    assert.deepEqual(names(buildValueOptions(values, 'tom hanks', { allowCreate: true })), ['Tom Hanks', '+tom hanks'])
    // 合并时挑目标：不能新建，也不列自己
    assert.deepEqual(names(buildValueOptions(values, '陈', {})), [])
    assert.deepEqual(names(buildValueOptions(values, '张', { exclude: new Set([1]) })), ['张国荣', '小张'])
    assert.equal(buildValueOptions(values, '', { limit: 2 }).options.length, 2)

    // 维度下只有一层取值：候选默认只取直接子标签；要连历史数据里更深的标签一起列时，
    // 同名的只留层级最浅的那个
    const children = new Map([
      [30, [{ id: 35, name: '动作' }, { id: 31, name: '剧情' }]],
      [31, [{ id: 36, name: '动作' }, { id: 32, name: '文艺片' }]],
    ])
    const childrenOf = id => children.get(id) ?? []
    assert.deepEqual(collectFacetValues(30, childrenOf).map(tag => tag.id), [31, 35])
    assert.deepEqual(collectFacetValues(30, childrenOf, true).map(tag => tag.id), [31, 35, 32])
  })

  // ── 整理：添加取值、媒体信息、随机挑选、未整理清单 ──

  // 标签作为取值时所属的维度：与后端一致，只有维度下面的标签算覆盖了这个维度，
  // 维度本身（历史数据里直接挂在文件上的）不算
  const rootOf = id => {
    let tag = TAGS.find(item => item.id === id)
    if (!tag || tag.parent_id == null) return undefined
    while (tag && tag.parent_id != null) {
      const parentId = tag.parent_id
      tag = TAGS.find(item => item.id === parentId)
    }
    return tag?.id
  }

  /**
   * 让文件查询的桩按一份可变的「服务端文件表」作答。
   *
   * 带 missing_facets 时只返回缺维度的文件（未整理清单）；页大小可以调小来模拟分页。
   *
   * @param rows 服务端的文件，用例里直接改它来模拟数据变化
   * @param pageSize 一页最多返回多少个
   * @returns 收到的查询，按先后顺序
   */
  function serveFiles(rows, pageSize = 500) {
    const queries = []
    fileApi.search = async query => {
      queries.push(query)
      const missing = query.missing_facets
      const list = rows
        .filter(row => !missing || missing.some(facet => !row.tag_ids.some(id => rootOf(id) === facet)))
        .map(row => ({ type: 'video', ...row, tag_ids: [...row.tag_ids] }))
      const offset = query.offset ?? 0
      const page = list.slice(offset, offset + Math.min(query.limit ?? pageSize, pageSize))
      return { files: page, total: list.length, has_more: offset + page.length < list.length }
    }
    return queries
  }

  await test('TASK-048: assigning a value backfills the loaded files before the list reloads', async () => {
    const { store, tab, tags, library, queries } = setup({ facetId: 30, valueId: 31 })
    tags.lastLoadedRoot = 'A'
    await store.search()
    const created = { id: 13, name: '陈凯歌', parent_id: 10, file_count: 0, created_at: '', color: '#6366f1' }
    let body
    libraryApi.assignValues = async request => { body = request; return { tags: [created], files: 2 } }
    tagApi.getAll = async () => [...TAGS, created]
    // 让随后的列表重载悬着：这期间界面上看到的只能来自本地回填
    let finishReload
    fileApi.search = query => {
      queries.push(query)
      return new Promise(resolve => {
        finishReload = () => resolve({
          files: [
            { id: 1, name: 'a.mp4', type: 'video', tag_ids: [31, 13] },
            { id: 2, name: 'b.mp4', type: 'video', tag_ids: [13] },
            { id: 3, name: 'c.mp4', type: 'video', tag_ids: [31] },
          ],
          total: 3,
          has_more: false,
        })
      })
    }
    const count = queries.length, revision = library.revision
    const result = await library.assignValues([1, 2], 10, ['陈凯歌'])
    assert.deepEqual(body, { file_ids: [1, 2], facet_id: 10, names: ['陈凯歌'] })
    assert.equal(result.files, 2)
    // 新取值进了标签树，已加载的两个文件就地补上了标签
    assert.equal(tags.tagMap.get(13)?.name, '陈凯歌')
    assert.deepEqual(store.files.map(file => [...file.tag_ids]), [[31, 13], [13]])
    await flush()
    // 墙与计数过期；两个文件各回填一次，列表只按原位置重载一次
    assert.equal(library.revision > revision, true)
    assert.equal(queries.length, count + 1)
    assert.deepEqual(queries.at(-1).tag_groups, [[31, 32]])
    assert.equal(tab.isLoading, true)
    finishReload(); await flush()
    assert.equal(tab.isLoading, false)
    assert.deepEqual(store.files.map(file => file.id), [1, 2, 3])
    tagApi.getAll = async () => []
  })

  await test('single-value facet: replaced values leave the loaded files after assignValues and assignTagsToFiles', async () => {
    const { store, tags, library } = setup()
    await store.search()
    // 「类型」改为不可交叉：一个文件只有一个取值
    const exclusiveTags = TAGS.map(tag => (tag.id === 30 ? { ...tag, facet_multi: false } : { ...tag }))
    tags.tags = exclusiveTags.map(tag => ({ ...tag }))
    tagApi.getAll = async () => exclusiveTags.map(tag => ({ ...tag }))
    assert.equal(isExclusiveFacet(tags.tagMap.get(30)), true)
    assert.equal(isExclusiveFacet(tags.tagMap.get(10)), false)
    assert.equal(isExclusiveFacet({ id: 1, name: '取值', parent_id: 30, facet_multi: false }), false)
    // 让随后的列表重载悬着：断言的只能是本地回填
    fileApi.search = () => new Promise(() => {})
    const comedy = { id: 33, name: '喜剧', parent_id: 30, file_count: 0, created_at: '', color: '#6366f1' }
    let body
    libraryApi.assignValues = async request => {
      body = request
      return { tags: [comedy], files: 2, removed_tag_ids: [31], replaced_files: 1 }
    }
    const result = await library.assignValues([1, 2], 30, ['喜剧'])
    assert.deepEqual(body, { file_ids: [1, 2], facet_id: 30, names: ['喜剧'] })
    assert.equal(result.replaced_files, 1)
    // 文件 1 原有的「剧情」被替换掉，两个文件都只剩「喜剧」
    assert.deepEqual(store.files.map(file => [...file.tag_ids]), [[33], [33]])

    // 拖放、批量标签弹窗走的 assignTagsToFiles 同样去掉被替换的旧取值
    let assigned
    tagApi.batchAssign = async (fileIds, tagIds) => {
      assigned = [fileIds, tagIds]
      return { success: true, files: fileIds.length, tags: tagIds.length, removed_tag_ids: [33], replaced_files: 2 }
    }
    const dropped = await tags.assignTagsToFiles([1, 2, 1], [31])
    assert.deepEqual(assigned, [[1, 2], [31]])
    assert.equal(dropped.replaced_files, 2)
    assert.deepEqual(store.files.map(file => [...file.tag_ids]), [[31], [31]])
    // 没有目标时不发请求，返回同样的形状
    assert.deepEqual(await tags.assignTagsToFiles([], [31]), {
      success: true, files: 0, tags: 0, removed_tag_ids: [], replaced_files: 0,
    })
    tagApi.getAll = async () => []
  })

  await test('TASK-050: media meta edits are written back in place without reloading the list', async () => {
    const { store, tab, queries } = setup()
    await store.search()
    store.selectFile(1)
    // 刷新之后，选中项另留着一份刷新前的记录
    await store.search()
    const count = queries.length
    const summary = { id: 1, name: 'a.mp4', type: 'video', tag_ids: [31] }
    store.applyMediaMeta({ ...summary, title: '活着', year: 1994, cover_path: 'A/movies/huozhe.jpg', cover_custom: true })
    const listed = store.files.find(file => file.id === 1)
    assert.equal(listed.title, '活着'); assert.equal(listed.year, 1994)
    assert.equal(listed.cover_path, 'A/movies/huozhe.jpg'); assert.equal(listed.cover_custom, true)
    assert.equal(tab.selectedRecords.get(1).title, '活着')
    // 改用视频截图作封面：cover_mode 跟着回填，手动封面已由服务端清掉
    store.applyMediaMeta({ ...summary, title: '活着', cover_mode: 'thumbnail' })
    assert.equal(listed.cover_mode, 'thumbnail'); assert.equal(listed.cover_path, null)
    assert.equal(tab.selectedRecords.get(1).cover_mode, 'thumbnail')
    // 摘要里没有的字段就是清空了
    store.applyMediaMeta(summary)
    assert.equal(listed.title, null); assert.equal(listed.year, null)
    assert.equal(listed.cover_path, null); assert.equal(listed.cover_custom, false)
    assert.equal(listed.cover_mode, null)
    await flush()
    assert.equal(queries.length, count)
    assert.equal(store.selectedCount, 1)
    // 其他浏览模式的列表不带媒体信息，不回填
    tab.browseMode = 'all'
    store.applyMediaMeta({ ...summary, title: '活着' })
    assert.equal(listed.title, null)
  })

  await test('TASK-054: random pick selects a loaded file, fetches an unloaded one and leaves walls first', async () => {
    const { store, tab } = setup()
    const rows = Array.from({ length: 5 }, (_, index) => ({ id: index + 1, name: `${index + 1}.mp4`, tag_ids: [31] }))
    const queries = serveFiles(rows, 2)
    // 列表还没加载出来：没有可挑的
    assert.equal(await store.pickRandomLibraryFile(undefined, () => 0), null)
    await store.search()
    assert.equal(store.files.length, 2); assert.equal(store.totalCount, 5)

    let picked = await store.pickRandomLibraryFile(undefined, () => 0)
    assert.equal(picked.file.id, 1); assert.equal(picked.index, 0)
    assert.deepEqual([...tab.selectedIds], [1]); assert.equal(tab.activeId, 1)
    // 又抽中正在看的那一个：换成下一个
    picked = await store.pickRandomLibraryFile(undefined, () => 0)
    assert.equal(picked.file.id, 2); assert.equal(picked.index, 1)
    assert.deepEqual([...tab.selectedIds], [2])

    // 抽中还没加载到的：只把那一项取回来记作选中项，列表不动
    const count = queries.length
    picked = await store.pickRandomLibraryFile(undefined, () => 0.99)
    assert.equal(picked.file.id, 5); assert.equal(picked.index, -1)
    assert.equal(queries.length, count + 1)
    assert.equal(queries.at(-1).offset, 4); assert.equal(queries.at(-1).limit, 1)
    assert.deepEqual(queries.at(-1).roots, ['A/movies'])
    assert.equal(store.files.length, 2)
    assert.deepEqual([...tab.selectedIds], [5]); assert.equal(tab.activeId, 5)
    assert.equal(tab.selectedRecords.get(5).name, '5.mp4')

    // 停在取值墙上没有文件可挑：先回到「全部」再挑
    await store.setLibraryView({ facetId: 10 })
    assert.equal(isLibraryWall(tab.library), true)
    picked = await store.pickRandomLibraryFile(undefined, () => 0)
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [], unsorted: false })
    assert.equal(picked.file.id, 1)

    // 没有结果、标签页已关、不在媒体库里：都没有可挑的
    rows.length = 0
    await store.search()
    assert.equal(await store.pickRandomLibraryFile(undefined, () => 0), null)
    assert.equal(await store.pickRandomLibraryFile('closed-tab'), null)
    tab.browseMode = 'all'
    assert.equal(await store.pickRandomLibraryFile(), null)
  })

  /**
   * 未整理清单里选中第一个文件并给它补全维度：服务端不再把它算进清单。
   * 清单共四个文件，一页两个。
   */
  async function completeFirstUnsorted() {
    const context = setup({ unsorted: true })
    const rows = [
      { id: 1, name: 'a.mp4', tag_ids: [31, 11] },
      { id: 2, name: 'b.mp4', tag_ids: [] },
      { id: 3, name: 'c.mp4', tag_ids: [31] },
      { id: 4, name: 'd.mp4', tag_ids: [] },
    ]
    const queries = serveFiles(rows, 2)
    const { store } = context
    await store.search()
    assert.deepEqual(store.files.map(file => file.id), [1, 2])
    assert.equal(store.totalCount, 4); assert.equal(store.hasMore, true)
    store.selectFile(1)
    // a.mp4 只缺演员：补上
    rows[0].tag_ids.push(21)
    store.addTagsToFiles([1], [21])
    await flush()
    return { ...context, rows, queries }
  }

  await test('TASK-044: a file completed in the unsorted list stays until it is deselected', async () => {
    const { store, tab, rows, queries } = await completeFirstUnsorted()
    // 它还选着（多半正在详情栏里接着加第二位演员）：卡片留在原位，数量也把它算上
    assert.deepEqual(queries.at(-1).missing_facets, [30, 10, 20])
    assert.deepEqual(store.files.map(file => file.id), [1, 2, 3])
    assert.equal(store.totalCount, 4)
    assert.deepEqual([...tab.selectedIds], [1]); assert.equal(tab.activeId, 1)
    // 再刷新一次，还选着就还留着
    store.queueLibraryRefresh(); await flush()
    assert.deepEqual(store.files.map(file => file.id), [1, 2, 3])
    assert.equal(store.totalCount, 4)
    // 往下加载：留下的那一项不在服务端的结果里，不占偏移
    await store.loadMore()
    assert.equal(queries.at(-1).offset, 2)
    assert.deepEqual(store.files.map(file => file.id), [1, 2, 3, 4])
    assert.equal(store.hasMore, false)
    // 改选别的：补全的那一项这才离开清单
    store.selectFile(2)
    await flush()
    assert.deepEqual(store.files.map(file => file.id), [2, 3, 4])
    assert.equal(store.totalCount, 3)
    // 仍然缺维度、却不在新结果里的选中项（文件被删了）不算补全，不留
    store.selectFile(3)
    rows.splice(rows.findIndex(row => row.id === 3), 1)
    store.queueLibraryRefresh(); await flush()
    assert.deepEqual(store.files.map(file => file.id), [2, 4])
    assert.equal(store.selectedCount, 0)
  })

  await test('TASK-054: random pick skips the kept file when it asks the server for an unloaded one', async () => {
    const { store, tab, queries } = await completeFirstUnsorted()
    assert.deepEqual(store.files.map(file => file.id), [1, 2, 3])
    // 一共四项（服务端三项加留下的一项），抽中最后一项：服务端的偏移要把留下的那一项扣掉
    const picked = await store.pickRandomLibraryFile(undefined, () => 0.99)
    assert.equal(queries.at(-1).offset, 2); assert.equal(queries.at(-1).limit, 1)
    assert.equal(picked.file.id, 4); assert.equal(picked.index, -1)
    assert.deepEqual([...tab.selectedIds], [4])
    // 选择换了，留下的那一项随之离开清单
    await flush()
    assert.deepEqual(store.files.map(file => file.id), [2, 3])
    assert.equal(store.totalCount, 3)
  })

  // ── 未整理清单按维度看 ──

  await test('TASK-055: the unsorted list narrows to one facet and falls back when the facet is gone', async () => {
    const { store, tab, tags, queries } = setup({ unsorted: true, facetId: 10 })
    await store.search()
    // 只查缺「导演」的条目，不带取值与附加条件
    assert.deepEqual(queries.at(-1).missing_facets, [10])
    assert.deepEqual(queries.at(-1).tag_groups, [])
    assert.equal(isLibraryWall(tab.library), false)
    assert.equal(isTagLitInLibrary(tab.library, 10), false)
    // 「导演」不再是维度：位置退回全部缺失，查询按仍在的维度
    tags.tags = tags.tags.map(tag => (tag.id === 10 ? { ...tag, facet_kind: null } : tag))
    await store.search()
    assert.deepEqual(queries.at(-1).missing_facets, [30, 20])
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [], unsorted: true })
  })

  await test('TASK-055: a facet taken out of the library sends the tab back to all missing', async () => {
    const { store, tab, library, queries } = setup({ unsorted: true, facetId: 10 })
    library.libraries[0].facet_ids = [30, 20]
    await store.search()
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [], unsorted: true })
    assert.deepEqual(queries.at(-1).missing_facets, [30, 20])
    // 只剩一个维度时仍停在未整理清单里，但不按维度看（芯片条不显示，与全部缺失等价）
    library.libraries[0].facet_ids = [30]
    await store.setLibraryView({ unsorted: true, facetId: 30 })
    assert.deepEqual(queries.at(-1).missing_facets, [30])
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [], unsorted: true })
    // Esc 一步就回到「全部」，不再先空退一步
    assert.equal(store.stepBackLibraryView(), true)
    assert.equal(tab.library.unsorted, false)
    await flush()
    // 按维度看时另一个维度被移出库：所看的维度虽然还在，也回到全部缺失（重启后从落盘数据恢复的同样收回）
    library.libraries[0].facet_ids = [30, 20]
    await store.setLibraryView({ unsorted: true, facetId: 30 })
    assert.equal(tab.library.facetId, 30)
    library.libraries[0].facet_ids = [30]
    await store.search()
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [], unsorted: true })
    assert.deepEqual(queries.at(-1).missing_facets, [30])
    // 一个维度都不剩：离开未整理清单
    library.libraries[0].facet_ids = []
    await store.search()
    assert.equal(tab.library.unsorted, false)
  })

  await test('TASK-055: picking a facet in the unsorted list keeps the selection; a bare facet patch leaves it', async () => {
    const { store, tab, queries } = setup({ unsorted: true })
    await store.search()
    store.selectFile(2)
    tab.scrollTop = 120
    assert.equal(tab.selectedIds.size, 1)
    // 必须显式带上 unsorted: true 才停在未整理清单里
    await store.setLibraryView({ unsorted: true, facetId: 10 })
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: 10, valueId: null, conds: [], unsorted: true })
    assert.deepEqual(queries.at(-1).missing_facets, [10])
    // 筛选条件变了：选择留着，回到顶部
    assert.deepEqual([...tab.selectedIds], [2]); assert.equal(tab.activeId, 2)
    assert.equal(tab.scrollTop, 0)
    // 未整理清单不带取值与条件，补丁里给了也不要
    await store.setLibraryView({ unsorted: true, facetId: 20, valueId: 21, conds: [40] })
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: 20, valueId: null, conds: [], unsorted: true })
    // 没带 unsorted 的维度补丁：离开未整理清单、进到这个维度的墙
    await store.setLibraryView({ facetId: 30 })
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: 30, valueId: null, conds: [], unsorted: false })
    assert.equal(isLibraryWall(tab.library), true)
  })

  await test('TASK-055: Esc goes from one facet back to all missing, then to the whole library', async () => {
    const { store, tab } = setup({ unsorted: true, facetId: 10 })
    assert.equal(store.stepBackLibraryView(), true)
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [], unsorted: true })
    assert.equal(store.stepBackLibraryView(), true)
    assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [], unsorted: false })
    assert.equal(store.stepBackLibraryView(), false)
    await flush()
  })

  await test('TASK-055: in a facet-narrowed list a file that got the facet stays until it is deselected', async () => {
    const { store, tab, library } = setup({ unsorted: true, facetId: 20 })
    const rows = [
      { id: 1, name: 'a.mp4', tag_ids: [31, 11] },
      { id: 2, name: 'b.mp4', tag_ids: [] },
      { id: 3, name: 'c.mp4', tag_ids: [31, 11, 21] },
    ]
    const queries = serveFiles(rows)
    await store.search()
    assert.deepEqual(queries.at(-1).missing_facets, [20])
    assert.deepEqual(store.files.map(file => file.id), [1, 2])
    // b.mp4 补上了演员，还缺类型与导演：按演员看已经整理好，服务端不再返回它
    store.selectFile(2)
    rows[1].tag_ids.push(21)
    store.addTagsToFiles([2], [21])
    await flush()
    assert.deepEqual(store.files.map(file => file.id), [1, 2])
    assert.equal(store.totalCount, 2)
    // 判定口径：按维度看只看这个维度，不按维度看时缺任何一个都算
    const lib = library.libraries[0]
    assert.equal(library.isStillUnsorted(lib, tab.library, [21]), false)
    assert.equal(library.isStillUnsorted(lib, tab.library, [11]), true)
    assert.equal(library.isStillUnsorted(lib, { ...tab.library, facetId: null }, [21]), true)
    assert.equal(library.isStillUnsorted(lib, { ...tab.library, facetId: null }, [31, 11, 21]), false)
    // 改选别的：补上的那一项这才离开清单
    store.selectFile(1)
    await flush()
    assert.deepEqual(store.files.map(file => file.id), [1])
    assert.equal(store.totalCount, 1)
  })

  // ── 组件里的提交路径 ──

  await test('TASK-050: the detail section shows the file stem by default and validates manual edits', async () => {
    const { store, library, tags, queries } = setup()
    // 不在这个库里的维度「系列」及其取值：属于别的媒体库，「其他标签」里不显示
    tags.tags = [
      ...tags.tags,
      { id: 50, name: '系列', parent_id: null, facet_kind: 'category', file_count: 0, created_at: '', color: '#6366f1' },
      { id: 51, name: '盗梦', parent_id: 50, file_count: 0, created_at: '', color: '#6366f1' },
    ]
    fileApi.search = async query => {
      queries.push(query)
      return {
        files: [{ id: 1, name: 'Inception.2010.1080p.mkv', path: 'A/movies/Inception.2010.1080p.mkv', type: 'video', tag_ids: [31, 40, 51, 20] }],
        total: 1,
        has_more: false,
      }
    }
    await store.search()
    const file = store.files[0]
    const updates = []
    // 服务端：省略的字段不动，null 表示清空；封面来源与手动封面互斥（Repo.set_media_meta）：
    // 给出 cover_path（含 null）就清掉 cover_mode，cover_mode='thumbnail' 时清掉 cover_path
    const meta = { title: null, year: null, cover_path: null, cover_mode: null }
    fileApi.updateMediaMeta = async (id, body) => {
      updates.push([id, body])
      Object.assign(meta, body)
      if ('cover_path' in body && body.cover_mode !== 'thumbnail') meta.cover_mode = null
      if (meta.cover_mode === 'thumbnail') meta.cover_path = null
      return { id, name: file.name, type: 'video', tag_ids: [31, 40], ...meta, cover_custom: !!meta.cover_path }
    }
    const { state, stop } = await setupActions(
      '/src/components/library/LibraryMetaSection.vue', { file, library: library.allLibraries[0], selectedCount: 1 }
    )
    try {
      // 每个维度一行，只列文件上实际挂着的取值；不属于任何媒体库的普通标签另起一行，
      // 别的库的维度取值（盗梦）、直接挂着的维度（演员，历史数据）都不显示
      assert.deepEqual(
        state.rows.value.map(row => [row.facet.id, row.tags.map(tag => tag.id)]),
        [[30, [31]], [10, []], [20, []]]
      )
      assert.deepEqual(state.otherTags.value.map(item => item.label), ['收藏'])
      // 没有片名：默认显示去掉扩展名的文件名，不再给「从文件名里认出」的建议
      assert.equal(state.displayTitle.value, 'Inception.2010.1080p')
      assert.equal('guess' in state, false); assert.equal('applyGuess' in state, false)

      const count = queries.length
      state.startEdit(); state.draft.title = 'Inception'; state.setYear('2010')
      await state.saveMeta()
      assert.deepEqual(updates.at(-1), [1, { title: 'Inception', year: 2010 }])
      assert.equal(file.title, 'Inception'); assert.equal(file.year, 2010)
      assert.equal(state.displayTitle.value, 'Inception')

      // 年份填得不对：就地说明，不发请求；没改动也不发请求
      state.startEdit(); state.setYear('18')
      await state.saveMeta()
      assert.match(state.metaError.value, /四位数字/)
      assert.equal(state.editing.value, true)
      state.setYear('2010')
      await state.saveMeta()
      assert.equal(updates.length, 1); assert.equal(state.editing.value, false)

      // 清空片名发 null，卡片退回显示文件名
      state.startEdit(); state.draft.title = '  '
      await state.saveMeta()
      assert.deepEqual(updates.at(-1), [1, { title: null, year: 2010 }])
      assert.equal(file.title, null); assert.equal(file.year, 2010)

      // 小封面图的提示写出当前封面的来源：视频没有同名图片时用的是自身的画面
      assert.equal(state.coverSourceText.value, '视频画面')
      assert.equal(state.canResetCover.value, false)
      assert.equal(state.customCoverUrl.value, '')
      await state.changeCover('A/movies/poster.jpg')
      assert.deepEqual(updates.at(-1), [1, { cover_path: 'A/movies/poster.jpg' }])
      assert.equal(file.cover_custom, true)
      assert.equal(state.coverSourceText.value, '自定义图片')
      assert.equal(state.canResetCover.value, true)
      assert.match(state.customCoverUrl.value, /by-path\?path=A%2Fmovies%2Fposter\.jpg&size=medium-fit/)
      // 重置：只发 cover_path: null
      await state.changeCover(null)
      assert.deepEqual(updates.at(-1), [1, { cover_path: null }])
      assert.equal(file.cover_custom, false)
      assert.deepEqual(messages.at(-1), ['success', '封面已重置'])

      // 不再提供「使用视频截图」；历史数据里固定用视频截图的文件也能重置，截图模式一并取消
      assert.equal('useOwnFrameCover' in state, false); assert.equal('handleCoverCommand' in state, false)
      await state.submitMeta({ cover_mode: 'thumbnail' })
      assert.deepEqual([state.coverSourceText.value, state.canResetCover.value], ['视频画面', true])
      await state.changeCover(null)
      assert.deepEqual(updates.at(-1), [1, { cover_path: null }])
      assert.deepEqual([file.cover_mode, file.cover_custom], [null, false])
      assert.equal(state.canResetCover.value, false)

      // 这些修改都只回填这一项，列表没有重载
      await flush()
      assert.equal(queries.length, count)
    } finally { stop() }
  })

  await test('TASK-047: a value page renames its tag and explains a duplicate name', async () => {
    const { store, tags, library } = setup({ facetId: 10, valueId: 12 })
    await store.search()
    const { state, stop } = await setupActions('/src/components/library/LibraryValueHead.vue', {
      library: library.allLibraries[0], facet: tags.tagMap.get(10), value: tags.tagMap.get(12),
    })
    try {
      const calls = []
      tagApi.update = async (id, body) => {
        calls.push([id, body])
        throw { response: { status: 409, data: { detail: '同级下已存在同名标签' } } }
      }
      state.startRename()
      assert.equal(state.renameDraft.value, '冯小刚')
      // 没改、空名字：都不发请求
      await state.saveRename()
      assert.equal(state.renaming.value, false)
      state.startRename(); state.renameDraft.value = '   '
      await state.saveRename()
      assert.deepEqual(messages.at(-1), ['warning', '名字不能是空的'])
      assert.equal(calls.length, 0)
      // 同一维度下已经有这个名字：指给用户「合并」，输入框留着
      state.renameDraft.value = ' 张艺谋 '
      await state.saveRename()
      assert.deepEqual(calls.at(-1), [12, { name: '张艺谋' }])
      assert.equal(messages.at(-1)[0], 'error')
      assert.match(messages.at(-1)[1], /已经有导演“张艺谋”了.*合并/)
      assert.equal(state.renaming.value, true)

      tagApi.update = async (id, body) => ({ ...TAGS.find(tag => tag.id === id), ...body })
      state.renameDraft.value = '冯导'
      await state.saveRename()
      assert.equal(tags.tagMap.get(12).name, '冯导')
      assert.equal(state.renaming.value, false)
      assert.deepEqual(messages.at(-1), ['success', '已把“冯小刚”改名为“冯导”'])
      await flush()
    } finally { stop() }
  })

  await test('TASK-047: merging a value moves the page to the kept one', async () => {
    const { store, tab, tags, library } = setup({ facetId: 10, valueId: 12, conds: [31] })
    tags.lastLoadedRoot = 'A'
    const rows = [{ id: 1, name: 'a.mp4', tag_ids: [12, 31] }, { id: 2, name: 'b.mp4', tag_ids: [12, 11, 31] }]
    const queries = serveFiles(rows)
    await store.search()
    const { state, stop } = await setupActions('/src/components/library/LibraryValueHead.vue', {
      library: library.allLibraries[0], facet: tags.tagMap.get(10), value: tags.tagMap.get(12),
    })
    const previousConfirm = ElMessageBox.confirm
    try {
      const merges = []
      tagApi.merge = async (source, target) => {
        merges.push([source, target])
        // 服务端：文件改挂到目标上，已经有目标的不重复挂
        for (const row of rows) row.tag_ids = [...new Set(row.tag_ids.map(id => (id === source ? target : id)))]
        return { success: true, target_id: target, files: 2 }
      }
      tagApi.getAll = async () => TAGS.filter(tag => tag.id !== 12)
      // 在确认框里点了取消：什么都不做
      let asked
      ElMessageBox.confirm = async text => { asked = text; throw new Error('cancel') }
      state.startMerge()
      await state.confirmMerge(tags.tagMap.get(11))
      assert.match(asked, /把“冯小刚”名下的影片并入“张艺谋”，“冯小刚”会被删除。这一步不能撤销。/)
      assert.equal(merges.length, 0); assert.equal(state.merging.value, true)

      ElMessageBox.confirm = async () => 'confirm'
      await state.confirmMerge(tags.tagMap.get(11))
      assert.deepEqual(merges, [[12, 11]])
      assert.equal(state.merging.value, false)
      assert.deepEqual(messages.at(-1), ['success', '已把“冯小刚”合并到“张艺谋”，2 部影片改挂了过去'])
      // 已加载的文件就地改挂，标签页的位置跟到保留下来的取值上，附加条件不丢
      assert.deepEqual(store.files.map(file => [...file.tag_ids]), [[11, 31], [11, 31]])
      await flush()
      assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: 10, valueId: 11, conds: [31], unsorted: false })
      assert.equal(tags.tagMap.has(12), false)
      assert.deepEqual(queries.at(-1).tag_groups, [[11], [31, 32]])
    } finally {
      ElMessageBox.confirm = previousConfirm
      tagApi.getAll = async () => []
      stop()
    }
  })

  // ── 标签面板：维度默认折叠 ──

  // 展开状态要经过 fetchTags 才会算出来，所以这一节都先换上返回整棵树的桩再 loadTags。
  // 「收藏」下面多挂一个普通子标签，用来看普通父标签的行为没变
  const WATCHED = { id: 41, name: '已看', parent_id: 40, file_count: 0, created_at: '', color: '#6366f1' }
  const serveTagTree = () => { tagApi.getAll = async () => [...TAGS, WATCHED].map(tag => ({ ...tag })) }
  const EXPANDED_FACETS_KEY = 'taghive:tag-expanded-facets'
  const ids = nodes => nodes.map(node => node.tag.id)

  await test('tag panel collapses facets by default and remembers manual expansion', async () => {
    serveTagTree()
    try {
      const tags = useTagStore()
      await tags.loadTags(undefined)
      // 维度只列自己，普通父标签照旧展开
      assert.deepEqual(ids(tags.flatTagList), [10, 20, 30, 40, 41])
      assert.equal(storage.has(EXPANDED_FACETS_KEY), false)
      tags.toggleExpand(30)
      assert.deepEqual(ids(tags.flatTagList), [10, 20, 30, 31, 32, 40, 41])
      assert.equal(storage.get(EXPANDED_FACETS_KEY), '[30]')
      // 重取标签树不弹回折叠
      await tags.reloadTags()
      assert.deepEqual(ids(tags.flatTagList), [10, 20, 30, 31, 32, 40, 41])
      // 普通标签的手动折叠不记：重取后又展开（现状不变），也不进记忆
      tags.toggleExpand(40)
      assert.deepEqual(ids(tags.flatTagList), [10, 20, 30, 31, 32, 40])
      assert.equal(storage.get(EXPANDED_FACETS_KEY), '[30]')
      await tags.reloadTags()
      assert.deepEqual(ids(tags.flatTagList), [10, 20, 30, 31, 32, 40, 41])
      assert.equal(storage.get(EXPANDED_FACETS_KEY), '[30]')

      // 重启：新的 store 从 localStorage 恢复
      setActivePinia(createPinia())
      const restarted = useTagStore()
      await restarted.loadTags(undefined)
      assert.deepEqual(ids(restarted.flatTagList), [10, 20, 30, 31, 32, 40, 41])
      restarted.toggleExpand(30)
      assert.deepEqual(ids(restarted.flatTagList), [10, 20, 30, 40, 41])
      assert.equal(storage.get(EXPANDED_FACETS_KEY), '[]')
    } finally { tagApi.getAll = async () => [] }
  })

  await test('expanded-facet memory drops ids that are no longer facets', async () => {
    serveTagTree()
    const previousWarn = console.warn
    try {
      // 40 不是维度、999 不存在、'x' 不是数字：只有 10 留下
      storage.set(EXPANDED_FACETS_KEY, JSON.stringify([40, 999, 'x', 10]))
      const tags = useTagStore()
      await tags.loadTags(undefined)
      assert.deepEqual(ids(tags.flatTagList), [10, 11, 12, 20, 30, 40, 41])
      assert.equal(storage.get(EXPANDED_FACETS_KEY), '[10]')

      // 记录损坏：当作没有记录，全部维度折叠，不抛错
      storage.set(EXPANDED_FACETS_KEY, '{')
      setActivePinia(createPinia())
      let warned = 0
      console.warn = () => { warned++ }
      const broken = useTagStore()
      await broken.loadTags(undefined)
      console.warn = previousWarn
      assert.equal(warned, 1)
      assert.deepEqual(ids(broken.flatTagList), [10, 20, 30, 40, 41])
    } finally {
      console.warn = previousWarn
      tagApi.getAll = async () => []
    }
  })

  await test('becoming or ceasing to be a facet resets the row to its default', async () => {
    serveTagTree()
    const previousUpdate = tagApi.update
    try {
      const tags = useTagStore()
      await tags.loadTags(undefined)
      tagApi.update = async (id, body) => ({ ...tags.tagMap.get(id), ...body })
      // 刚设为维度：立刻折叠
      await tags.updateTag(40, { facet_kind: 'category' })
      assert.deepEqual(ids(tags.flatTagList), [10, 20, 30, 40])
      tags.toggleExpand(40)
      assert.deepEqual(JSON.parse(storage.get(EXPANDED_FACETS_KEY)), [40])
      // 不再是维度：照普通标签展开，记忆清掉
      await tags.updateTag(40, { facet_kind: null })
      assert.deepEqual(ids(tags.flatTagList), [10, 20, 30, 40, 41])
      assert.deepEqual(JSON.parse(storage.get(EXPANDED_FACETS_KEY)), [])
      // 中间没有重取就再设为维度：仍然折叠
      await tags.updateTag(40, { facet_kind: 'category' })
      assert.deepEqual(ids(tags.flatTagList), [10, 20, 30, 40])
      assert.deepEqual(JSON.parse(storage.get(EXPANDED_FACETS_KEY)), [])
      // 人物改分类，维度身份没变：展开状态与记忆都不动
      tags.toggleExpand(10)
      await tags.updateTag(10, { facet_kind: 'category' })
      assert.equal(tags.expandedTagIds.has(10), true)
      assert.deepEqual(JSON.parse(storage.get(EXPANDED_FACETS_KEY)), [10])
      await tags.updateTag(20, { facet_kind: 'category' })
      assert.equal(tags.expandedTagIds.has(20), false)
      assert.deepEqual(ids(tags.flatTagList), [10, 11, 12, 20, 30, 40])
      await flush()
    } finally {
      tagApi.update = previousUpdate
      tagApi.getAll = async () => []
    }
  })

  await test('collapsed sidebar lists facets without their values and counts hidden selections', async () => {
    serveTagTree()
    try {
      const tags = useTagStore()
      await tags.loadTags(undefined)
      assert.deepEqual(ids(flattenWithoutFacetValues(tags.tagTree)), [10, 20, 30, 40, 41])
      // 窄列不跟随面板的展开状态
      tags.toggleExpand(30)
      assert.deepEqual(ids(flattenWithoutFacetValues(tags.tagTree)), [10, 20, 30, 40, 41])
      // 数到取值下面更深的历史子标签，不数别的维度下的，也不数自己
      const genre = tags.tagTree.find(node => node.tag.id === 30)
      assert.equal(countDescendants(genre, id => id === 32 || id === 11 || id === 30), 1)
      assert.equal(countDescendants(genre, () => true), 2)
      assert.equal(countDescendants(genre, () => false), 0)
    } finally { tagApi.getAll = async () => [] }
  })

  await test('tag panel marks a collapsed facet with hidden selections, keeps memory during search, expands after creating a value; the workspace view lists no facets', async () => {
    const { tab, tags } = setup({ facetId: 10, valueId: 11, conds: [21] })
    serveTagTree()
    await tags.loadTags(undefined)
    // TagPanel 的 setup 顶层要建右键菜单的锚点：先把模块加载好，只在跑 setup 的那一下给 document 打桩
    await server.ssrLoadModule('/src/views/TagPanel.vue')
    let panel
    globalThis.document = { createElement: () => ({ style: {} }), body: { appendChild() {} } }
    try { panel = await setupActions('/src/views/TagPanel.vue') }
    finally { delete globalThis.document }
    const { state, stop } = panel
    const shown = () => ids(state.displayTagList.value)
    const previousConfirm = ElMessageBox.confirm, previousCreate = tagApi.create
    try {
      // 媒体库视角：只列本库的维度，普通标签「收藏」「已看」不列；
      // 当前取值与附加条件收在折叠的维度里，维度行的箭头上色；不自动展开
      assert.deepEqual(shown(), [10, 20, 30])
      assert.equal(state.hiddenLitCounts.value.get(10), 1)
      assert.equal(state.hiddenLitCounts.value.get(20), 1)
      assert.equal(state.hiddenLitCounts.value.has(30), false)
      assert.equal(state.isRowExpanded(tags.tagMap.get(10)), false)

      // 检索：命中的取值连同所属维度列出，箭头画成展开，点它不改记住的折叠状态
      state.searchQuery.value = '张'
      assert.deepEqual(shown(), [10, 11])
      assert.equal(state.isRowExpanded(tags.tagMap.get(10)), true)
      assert.equal(tags.expandedTagIds.has(10), false)
      state.toggleRowExpand(tags.tagMap.get(10))
      assert.equal(tags.expandedTagIds.has(10), false)
      assert.equal(storage.has(EXPANDED_FACETS_KEY), false)
      // 11 已经列出来，不再算「收在里面」
      assert.equal(state.hiddenLitCounts.value.has(10), false)
      state.searchQuery.value = ''
      assert.deepEqual(shown(), [10, 20, 30])

      // 维度已经展开、亮着的标签在收起的取值下面：点箭头是收起维度，提示不写「点击展开」
      const page = { ...tab.library }
      tab.library = { ...page, facetId: 30, valueId: 31, conds: [32] }
      tags.toggleExpand(30)
      assert.equal(state.hiddenLitCounts.value.has(30), false)
      tags.toggleExpand(31)
      assert.equal(state.hiddenLitCounts.value.get(30), 1)
      assert.equal(state.expandHint(tags.tagMap.get(30)), '里面有 1 个已选中的标签没有列出')
      // 维度收起：当前取值「剧情」与附加条件「文艺片」都收在里面
      tags.toggleExpand(31); tags.toggleExpand(30)
      assert.equal(state.expandHint(tags.tagMap.get(30)), '里面有 2 个已选中的标签，点击展开查看')
      tab.library = page

      // 在维度上「新建取值」：媒体库视角没有「新建」按钮，取值从维度的右键菜单建。
      // 打开对话框时父标签就是这个维度、不展开，建成后展开并记住
      tagApi.create = async body => ({ id: 99, file_count: 0, created_at: '', ...body })
      state.selectedTag.value = tags.tagMap.get(20)
      state.createChildTag()
      assert.equal(state.showCreateDialog.value, true)
      assert.equal(state.newTag.value.parentId, 20)
      assert.equal(tags.expandedTagIds.has(20), false)
      state.newTag.value.name = '章子怡'
      await state.createTag()
      assert.equal(tags.expandedTagIds.has(20), true)
      assert.ok(shown().includes(99))
      assert.ok(JSON.parse(storage.get(EXPANDED_FACETS_KEY)).includes(20))
      assert.deepEqual(messages.at(-1), ['success', '标签创建成功'])
      assert.equal(state.showCreateDialog.value, false)

      // 管理模式：不提示；全选只选本库的维度与取值，收起的维度里没列出的取值也算在内，批量删除的确认框写明个数
      state.toggleManageMode()
      assert.equal(state.hiddenLitCounts.value.size, 0)
      state.toggleManageSelectAll()
      assert.deepEqual([...state.manageScopedIds.value].sort((a, b) => a - b), [10, 11, 12, 20, 21, 30, 31, 32, 99])
      let asked
      ElMessageBox.confirm = async text => { asked = text; throw new Error('cancel') }
      await state.confirmBatchDeleteTags()
      // 10、30 仍折叠：11、12、31、32 没列出
      assert.equal(asked, '将删除选中的 9 个标签。选中的标签里有 4 个在收起的标签下面，当前没有列出。')
      tags.toggleExpand(10); tags.toggleExpand(30)
      await state.confirmBatchDeleteTags()
      assert.equal(asked, '将删除选中的 9 个标签。')
      tags.toggleExpand(10); tags.toggleExpand(30)
      state.toggleManageMode()

      // 工作区视角（需求：媒体库与工作区分开浏览）：浏览维度、取值连同取值下面的历史子标签一律不列、搜不到，
      // 也就没有「收在维度里的选中」提示。以前这里会数维度里直接点选的取值，现在维度根本不在面板里
      tab.browseMode = 'all'
      assert.deepEqual(shown(), [40, 41])
      assert.equal(state.emptyHint.value, '')
      for (const keyword of ['类型', '剧情', '文艺', '张艺谋', '演']) {
        state.searchQuery.value = keyword
        assert.deepEqual(shown(), [], keyword)
        assert.equal(state.emptyHint.value, '没有匹配的标签')
      }
      state.searchQuery.value = '收'
      assert.deepEqual(shown(), [40, 41])
      state.searchQuery.value = ''
      // 标签页条件里残留的取值即使被恢复成选中，也不会在维度行上提示（维度行根本不列）
      tags.selectedTagIds = new Set([31, 32])
      assert.equal(state.hiddenLitCounts.value.size, 0)
      assert.equal(state.expandHint(tags.tagMap.get(30)), undefined)
      // store 的「直接点选」判定不受影响：选中维度自己时后代是连带的
      tags.selectedTagIds = new Set([30, 31, 32])
      assert.equal(tags.isPickedDirectly(30), true)
      assert.equal(tags.isPickedDirectly(31), false)
      tags.clearSelection()
      // 悬停提示只在媒体库视角给
      assert.equal(state.rowHint(state.displayTagList.value[0]), undefined)
      // 新建弹窗的父标签候选就是工作区看得到的标签：不含维度与取值
      assert.deepEqual(state.createParentOptions.value.map(tag => tag.id), tags.workspaceTags.map(tag => tag.id))
      assert.deepEqual(state.createParentOptions.value.map(tag => tag.id), [40, 41])
      // 编辑弹窗的父标签候选同样不含维度与取值（自己与后代本来就排除）
      state.selectedTag.value = tags.tagMap.get(41)
      state.editTag()
      assert.deepEqual(state.editParentOptions.value.map(tag => tag.id), [40])
      state.showEditDialog.value = false

      // 普通父标签不受影响：从新建对话框选了折叠的父标签，建成后不展开；右键「创建子标签」仍在打开时展开
      tags.toggleExpand(40)
      assert.equal(tags.expandedTagIds.has(40), false)
      tagApi.create = async body => ({ id: 98, file_count: 0, created_at: '', ...body })
      state.newTag.value = { name: '想看', color: '#409EFF', icon: '', description: '', parentId: 40 }
      await state.createTag()
      assert.equal(tags.tagMap.get(98).parent_id, 40)
      assert.equal(tags.expandedTagIds.has(40), false)
      state.selectedTag.value = tags.tagMap.get(40)
      state.createChildTag()
      assert.equal(tags.expandedTagIds.has(40), true)
      state.showCreateDialog.value = false

      // 工作区视角的管理模式：全选只选工作区看得到的标签，维度与取值（含收起没列出的）都不会被牵连删除
      state.toggleManageMode()
      state.manageSelectedIds.value = new Set([10, 31, 40])
      assert.deepEqual(state.manageScopedIds.value, [40])
      state.toggleManageSelectAll()
      assert.equal(state.allManageSelected.value, true)
      assert.deepEqual([...state.manageScopedIds.value].sort((a, b) => a - b), [40, 41, 98])
      await state.confirmBatchDeleteTags()
      assert.equal(asked, '将删除选中的 3 个标签。')
      await flush()
    } finally {
      stop()
      ElMessageBox.confirm = previousConfirm
      tagApi.create = previousCreate
      tagApi.getAll = async () => []
    }
  })

  // ── 媒体库视角下侧栏只列本库的维度；删除媒体库连带删除只有它在用的维度 ──

  // 第二个库「剧集」用「编剧」与「导演」：编剧只有它在用，导演与「电影」共用
  const WRITER = [
    { id: 50, name: '编剧', parent_id: null, facet_kind: 'person' },
    { id: 51, name: '刘震云', parent_id: 50 },
  ].map(tag => ({ file_count: 0, created_at: '', color: '#6366f1', ...tag }))
  const SERIES = { ...LIBRARY, id: 2, name: '剧集', position: 1, facet_ids: [50, 10] }
  const serveWithWriter = () => { tagApi.getAll = async () => [...TAGS, WATCHED, ...WRITER].map(tag => ({ ...tag })) }
  const stubLibraryCounts = () => {
    const previous = { summary: libraryApi.summary, wall: libraryApi.wall, facetCounts: libraryApi.facetCounts }
    libraryApi.summary = async () => ({ total: 0, unsorted: 0, facets: {} })
    libraryApi.wall = async () => ({ library_id: 1, facet_id: 30, total: 0, values: [] })
    libraryApi.facetCounts = noFacetCounts
    return () => {
      libraryApi.summary = previous.summary; libraryApi.wall = previous.wall; libraryApi.facetCounts = previous.facetCounts
    }
  }
  const loadPanel = async () => {
    await server.ssrLoadModule('/src/views/TagPanel.vue')
    globalThis.document = { createElement: () => ({ style: {} }), body: { appendChild() {} } }
    try { return await setupActions('/src/views/TagPanel.vue') }
    finally { delete globalThis.document }
  }

  await test('visible tag tree keeps only the current library facets with their whole subtrees', async () => {
    const { tab, tags, library } = setup()
    serveWithWriter()
    const scope = effectScope()
    try {
      await tags.loadTags(undefined)
      library.libraries = [...library.libraries, { ...SERIES, facet_ids: [...SERIES.facet_ids] }]
      // 纯函数：只在顶层挑，整棵子树跟着走，按标签树原有的顺序，不让别的维度的取值冒成顶级
      assert.deepEqual(ids(pickFacetTrees(tags.tagTree, [50, 30])), [30, 50])
      assert.deepEqual(ids(pickFacetTrees(tags.tagTree, [30])[0].children), [31])
      assert.deepEqual(pickFacetTrees(tags.tagTree, []), [])
      assert.deepEqual([...collectTreeIds(pickFacetTrees(tags.tagTree, [30]))].sort(), [30, 31, 32])

      const visible = scope.run(() => useVisibleTagTree())
      assert.deepEqual(ids(visible.visibleTree.value), [10, 20, 30])
      assert.deepEqual(visible.libraryFacets.value.map(facet => facet.id), [30, 10, 20])
      assert.deepEqual([...visible.visibleTagIds.value].sort((a, b) => a - b), [10, 11, 12, 20, 21, 30, 31, 32])
      // 折叠后的窄列与面板共用这棵树：只列本库的维度
      assert.deepEqual(ids(flattenWithoutFacetValues(visible.visibleTree.value)), [10, 20, 30])
      // 换到「剧集」：编剧与导演，按标签树的顺序
      tab.library = { ...defaultLibraryView(), libraryId: 2 }
      assert.deepEqual(ids(visible.visibleTree.value), [10, 50])
      assert.deepEqual(visible.libraryFacets.value.map(facet => facet.id), [50, 10])
      // 当前库未知（被删了、清单没到）：空树，不退回显示全部
      tab.library = { ...defaultLibraryView(), libraryId: 9 }
      assert.deepEqual(visible.visibleTree.value, [])
      // 工作区视角（含全局视图）：媒体库与工作区分开浏览，去掉全部浏览维度（连同取值）的标签树，
      // 不论维度在不在某个库里（「编剧」只有剧集在用，同样不列）；以前这里是整棵标签树
      tab.browseMode = 'all'
      assert.deepEqual(ids(visible.visibleTree.value), [40])
      assert.deepEqual(ids(visible.visibleTree.value), ids(tags.workspaceTagTree))
      assert.deepEqual([...visible.visibleTagIds.value].sort((a, b) => a - b), [40, 41])
      assert.equal(visible.libraryFacets.value.length, 0)
      assert.deepEqual(ids(flattenWithoutFacetValues(visible.visibleTree.value)), [40, 41])
      tab.isGlobalView = true
      assert.deepEqual(ids(visible.visibleTree.value), [40])
      // 回到媒体库视角：照旧只列当前库的维度
      tab.isGlobalView = false
      tab.browseMode = 'library'; tab.library = { ...defaultLibraryView(), libraryId: 1 }
      assert.deepEqual(ids(visible.visibleTree.value), [10, 20, 30])
    } finally {
      scope.stop()
      tagApi.getAll = async () => []
    }
  })

  await test('tag panel in a library lists, searches, creates and bulk-deletes only within that library', async () => {
    const { tab, tags, library } = setup({ facetId: 20 })
    serveWithWriter()
    const restoreCounts = stubLibraryCounts()
    const previous = { confirm: ElMessageBox.confirm, create: tagApi.create, deleteMany: tagApi.deleteMany }
    await tags.loadTags(undefined)
    library.libraries = [...library.libraries, { ...SERIES, facet_ids: [...SERIES.facet_ids] }]
    const { state, stop } = await loadPanel()
    const shown = () => ids(state.displayTagList.value)
    try {
      assert.deepEqual(shown(), [10, 20, 30])
      assert.equal(state.emptyHint.value, '')
      // 检索搜不出范围之外的：普通标签、别的库的维度与取值
      state.searchQuery.value = '收藏'
      assert.deepEqual(shown(), [])
      assert.equal(state.emptyHint.value, '没有匹配的标签')
      state.searchQuery.value = '刘'
      assert.deepEqual(shown(), [])
      state.searchQuery.value = '巩'
      assert.deepEqual(shown(), [20, 21])
      state.searchQuery.value = ''

      // 新建：媒体库视角下没有「新建」按钮（需求：取值改由右键维度「新建取值」创建），
      // 以前按钮会默认选标签页停着的维度；现在父标签就是右键的那个维度，与标签页停在哪无关
      let created = 0
      tagApi.create = async body => { created++; return { id: 97, file_count: 0, created_at: '', ...body } }
      state.selectedTag.value = tags.tagMap.get(10)
      state.createChildTag()
      assert.equal(state.showCreateDialog.value, true)
      assert.equal(state.newTag.value.parentId, 10)
      assert.deepEqual(state.createParentOptions.value.map(tag => tag.id), [30, 10, 20])
      // 只能在本库的维度下建取值：把父标签清掉再提交，只提示不建
      state.newTag.value.name = '想看'
      state.newTag.value.parentId = null
      await state.createTag()
      assert.equal(created, 0)
      assert.deepEqual(messages.at(-1), ['warning', '媒体库里只能在本库的维度下新建取值；新建维度请到媒体库设置里添加'])
      // 别的库的维度同样不行
      state.newTag.value.parentId = 50
      await state.createTag()
      assert.equal(created, 0)
      state.showCreateDialog.value = false

      // 管理模式：范围外的勾选不算数，全选只选本库的维度与取值（含收起没列出的）
      state.toggleManageMode()
      state.manageSelectedIds.value = new Set([40, 51, 11])
      assert.deepEqual(state.manageScopedIds.value, [11])
      state.toggleManageSelectAll()
      assert.equal(state.allManageSelected.value, true)
      assert.deepEqual([...state.manageScopedIds.value].sort((a, b) => a - b), [10, 11, 12, 20, 21, 30, 31, 32])
      let asked, deleted
      ElMessageBox.confirm = async text => { asked = text }
      tagApi.deleteMany = async ids => { deleted = [...ids]; return { success: true, deleted_ids: ids } }
      await state.confirmBatchDeleteTags()
      assert.equal(asked, '将删除选中的 8 个标签。选中的标签里有 5 个在收起的标签下面，当前没有列出。')
      assert.deepEqual(deleted.sort((a, b) => a - b), [10, 11, 12, 20, 21, 30, 31, 32])
      await flush()
      // 换库时上一个范围里的勾选不带过去
      state.manageSelectedIds.value = new Set([10])
      tab.library = { ...defaultLibraryView(), libraryId: 2 }
      assert.equal(state.manageSelectedIds.value.size, 0)
      state.toggleManageMode()

      // 库没有可用的维度：空状态写明去设置里加（媒体库视角没有「新建」按钮，不再有按钮上的提示）
      library.libraries = [{ ...LIBRARY, facet_ids: [] }]
      tab.library = { ...defaultLibraryView(), libraryId: 1 }
      assert.deepEqual(shown(), [])
      assert.equal(state.emptyHint.value, '这个媒体库还没有浏览维度，可以在媒体库设置里添加')
      // 当前库未知：不写说明，等它就位
      tab.library = { ...defaultLibraryView(), libraryId: 9 }
      assert.equal(state.emptyHint.value, '')
      // 回到工作区视角：去掉浏览维度的标签树（以前是整棵树，「编剧」等维度也列着），父标签可以选「无」
      tab.browseMode = 'all'
      assert.deepEqual(shown(), [40, 41])
      state.openCreateDialog()
      assert.equal(state.showCreateDialog.value, true)
      assert.equal(state.newTag.value.parentId, null)
      state.showCreateDialog.value = false
      await flush()
    } finally {
      stop()
      restoreCounts()
      ElMessageBox.confirm = previous.confirm
      tagApi.create = previous.create
      tagApi.deleteMany = previous.deleteMany
      tagApi.getAll = async () => []
    }
  })

  await test('removing a library clears its own facets from files, filters and the tag tree', async () => {
    const { store, tab, tags, library } = setup({ facetId: 30, valueId: 31 })
    library.libraries = [...library.libraries, { ...SERIES, facet_ids: [10] }]
    let tree = TAGS, tagLoads = 0
    tagApi.getAll = async () => { tagLoads++; return tree.map(tag => ({ ...tag })) }
    const restoreCounts = stubLibraryCounts()
    const previous = { remove: libraryApi.remove, list: libraryApi.list }
    try {
      await store.search()

      // 另一个工作区标签页：过滤条件与已加载的文件上都带着要被删的取值「巩俐」
      const otherId = await store.addTab({ browseMode: 'all' })
      const other = store.tabList.find(item => item.id === otherId)
      other.searchQuery = { tags: [21, 40] }
      other.files = [{ id: 7, name: 'c.mp4', type: 'video', tag_ids: [21, 40] }]
      await store.switchTab(tab.id)
      other.dirty = false

      libraryApi.remove = async () => ({ success: true, deleted_facet_ids: [30, 20], deleted_tag_ids: [30, 20, 21, 31, 32] })
      tree = TAGS.filter(tag => ![30, 20, 21, 31, 32].includes(tag.id))
      let loads = tagLoads, revision = library.revision
      const result = await library.removeLibrary(1)
      await flush(); await flush()
      assert.deepEqual(result.deleted_facet_ids, [30, 20])
      assert.deepEqual(library.allLibraries.map(item => item.id), [2])
      // 标签树重取一次，墙与计数过期；停在被删库里的标签页落到剩下的库
      assert.equal(tagLoads, loads + 1)
      assert.equal(tags.tagMap.has(31), false)
      assert.equal(library.revision > revision, true)
      assert.equal(tab.library.libraryId, 2)
      assert.equal(tab.library.facetId, null)
      // 后台标签页：文件与过滤条件里的被删标签去掉，标记过期
      assert.deepEqual(other.files[0].tag_ids, [40])
      assert.deepEqual([...other.searchQuery.tags], [40])
      assert.equal(other.dirty, true)

      // 其他错误：照常抛出，本地什么都不改
      libraryApi.remove = async () => { throw new Error('boom') }
      loads = tagLoads
      await assert.rejects(() => library.removeLibrary(2), /boom/)
      assert.deepEqual(library.allLibraries.map(item => item.id), [2])
      assert.equal(tagLoads, loads)

      // 没有连带删除标签：不重取标签树
      library.libraries = [...library.libraries, { ...LIBRARY, id: 3, name: '纪录片', position: 2, facet_ids: [10] }]
      libraryApi.remove = async () => ({ success: true, deleted_facet_ids: [], deleted_tag_ids: [] })
      loads = tagLoads
      await library.removeLibrary(3)
      await flush()
      assert.equal(tagLoads, loads)
      assert.deepEqual(library.allLibraries.map(item => item.id), [2])

      // 404：库已经不在了（别的窗口删的或超时重发），不抛错，重取库清单与标签树
      let lists = 0
      libraryApi.remove = async () => { throw { response: { status: 404, data: { detail: '媒体库不存在' } } } }
      libraryApi.list = async () => { lists++; return [] }
      // 后台标签页按「张艺谋」与「收藏」过滤；别处已经连同导演维度删掉了「张艺谋」。
      // 「收藏」不在新取的标签树里（模拟别的工作区的标签），但它不是维度子树里的，不能当成被删的
      other.searchQuery = { tags: [11, 40] }
      tree = TAGS.filter(tag => ![30, 20, 21, 31, 32, 10, 11, 12, 40].includes(tag.id))
      loads = tagLoads
      const gone = await library.removeLibrary(2)
      await flush()
      assert.deepEqual(gone, { success: true, deleted_facet_ids: [], deleted_tag_ids: [], unlinked_files: 0 })
      assert.equal(lists, 1)
      assert.equal(tagLoads > loads, true)
      assert.equal(library.allLibraries.length, 0)
      assert.deepEqual([...other.searchQuery.tags], [40])
    } finally {
      restoreCounts()
      libraryApi.remove = previous.remove
      libraryApi.list = previous.list
      tagApi.getAll = async () => []
    }
  })

  await test('delete confirmation wording follows the backend preview', async () => {
    const PREVIEW = {
      deleted_facets: [{ id: 30, name: '类型', values: 2 }, { id: 20, name: '演员', values: 1 }],
      kept_facets: [{ id: 10, name: '导演' }],
      deleted_values: 4,
      unlinked_files: 12,
    }
    assert.equal(describeLibraryDeletion('电影', PREVIEW),
      '删除“电影”这个媒体库？将删除维度「类型」「演员」及其 3 个取值；共用维度「导演」保留，其下 1 个只用于本库的取值将删除；'
      + '12 个文件将失去相关标签。文件本身不会被删除。')
    // 超过三个维度只点名前三个
    const four = ['类型', '导演', '演员', '编剧'].map((name, index) => ({ id: index + 1, name, values: 0 }))
    assert.equal(describeLibraryDeletion('电影', { deleted_facets: four, kept_facets: [], deleted_values: 0, unlinked_files: 0 }),
      '删除“电影”这个媒体库？将删除「类型」「导演」「演员」等 4 个维度。文件本身不会被删除。')
    // 独占维度各自带取值：取值数是它们之和
    const valued = four.map((facet, index) => ({ ...facet, values: index + 1 }))
    assert.equal(describeLibraryDeletion('电影', { deleted_facets: valued, kept_facets: [], deleted_values: 10, unlinked_files: 0 }),
      '删除“电影”这个媒体库？将删除「类型」「导演」「演员」等 4 个维度及其 10 个取值。文件本身不会被删除。')
    // 维度都是共用的：只清空了几个取值、解除了几个文件的关联
    assert.equal(describeLibraryDeletion('电影', { deleted_facets: [], kept_facets: [{ id: 10, name: '导演' }], deleted_values: 2, unlinked_files: 5 }),
      '删除“电影”这个媒体库？共用维度「导演」保留，其下 2 个只用于本库的取值将删除；5 个文件将失去相关标签。文件本身不会被删除。')
    // 共用维度超过三个：只点名前三个
    const keptFour = ['导演', '演员', '编剧', '出品方'].map((name, index) => ({ id: index + 1, name }))
    assert.equal(describeLibraryDeletion('电影', { deleted_facets: [], kept_facets: keptFour, deleted_values: 0, unlinked_files: 0 }),
      '删除“电影”这个媒体库？共用维度「导演」「演员」「编剧」等 4 个保留。文件本身不会被删除。')
    assert.equal(describeLibraryDeletion('电影', { deleted_facets: [], kept_facets: [{ id: 10, name: '导演' }], deleted_values: 0, unlinked_files: 0 }),
      '删除“电影”这个媒体库？共用维度「导演」保留。文件本身不会被删除。')
    // 没有维度
    assert.equal(describeLibraryDeletion('电影', { deleted_facets: [], kept_facets: [], deleted_values: 0, unlinked_files: 0 }),
      '删除“电影”这个媒体库？标签不受影响。文件本身不会被删除。')
    // 预览没取到：兜底一句
    assert.equal(describeLibraryDeletion('电影', null),
      '删除“电影”这个媒体库？只有它在用的维度连同取值一并删除；共用维度保留，但只在本库范围内的文件会失去这些维度的标签，'
      + '因此没有文件的取值一并删除。文件本身不会被删除。')
    assert.equal(quoteNames(['甲', '乙']), '「甲」「乙」')
    assert.equal(quoteNames(['甲', '乙', '丙', '丁'], 3, '维度'), '「甲」「乙」「丙」等 4 个维度')
    assert.equal(quoteNames([]), '')
  })

  await test('delete confirmation asks the backend first, and the toast reports what went', async () => {
    const { store, tags, library } = setup()
    store.activeTab.browseMode = 'all'
    serveWithWriter()
    await tags.loadTags(undefined)
    folderApi.getTree = async () => emptyTree
    const restoreCounts = stubLibraryCounts()
    const previous = { remove: libraryApi.remove, preview: libraryApi.deletePreview, error: console.error }
    library.libraries = [{ ...LIBRARY, facet_ids: [30, 10, 20] }, { ...SERIES, facet_ids: [10] }]
    library.openDialog(1)
    const { state, stop } = await setupActions('/src/components/library/LibraryDialog.vue')
    const PREVIEW = {
      deleted_facets: [{ id: 30, name: '类型', values: 2 }, { id: 20, name: '演员', values: 1 }],
      kept_facets: [{ id: 10, name: '导演' }],
      deleted_values: 3,
      unlinked_files: 12,
    }
    try {
      console.error = () => {}
      // 预览还没到：写「正在统计」，删除按钮禁用
      const asked = []
      let answer
      libraryApi.deletePreview = id => { asked.push(id); return new Promise(resolve => { answer = resolve }) }
      const opening = state.startDelete()
      assert.equal(state.confirmingDelete.value, true)
      assert.deepEqual(asked, [1])
      assert.equal(state.previewLoading.value, true)
      assert.equal(state.deleteText.value, '删除“电影”这个媒体库？正在统计…')
      answer(PREVIEW)
      await opening
      assert.equal(state.previewLoading.value, false)
      assert.equal(state.deleteText.value, describeLibraryDeletion('电影', PREVIEW))

      // 取消后再进来：晚到的旧响应不写回
      let late
      libraryApi.deletePreview = () => new Promise(resolve => { late = resolve })
      const stale = state.startDelete()
      state.cancelDelete()
      assert.equal(state.confirmingDelete.value, false)
      const fresh = { ...PREVIEW, deleted_facets: [], deleted_values: 0, unlinked_files: 0 }
      libraryApi.deletePreview = async () => fresh
      await state.startDelete()
      late(PREVIEW); await stale
      assert.equal(state.deleteText.value, describeLibraryDeletion('电影', fresh))

      // 预览失败：兜底一句，照样能删
      libraryApi.deletePreview = async () => { throw new Error('offline') }
      state.cancelDelete()
      await state.startDelete()
      assert.equal(state.previewLoading.value, false)
      assert.equal(state.deleteText.value, describeLibraryDeletion('电影', null))

      // 成功提示按后端实际删掉的写
      library.libraries = [{ ...LIBRARY, facet_ids: [30, 20] }]
      libraryApi.remove = async () => ({ success: true, deleted_facet_ids: [30, 20], deleted_tag_ids: [30, 20, 21, 31, 32] })
      await state.removeLibrary()
      assert.deepEqual(messages.at(-1), ['success', '已删除媒体库“电影”，共删除 2 个维度、3 个取值'])
      assert.equal(library.dialog.open, false)
      await flush()

      // 只动了共用维度：清空了一个取值，几个文件失去了关联
      library.libraries = [{ ...LIBRARY, facet_ids: [10] }, { ...SERIES, facet_ids: [10] }]
      library.openDialog(1); await nextTick()
      assert.equal(state.confirmingDelete.value, false)
      libraryApi.deletePreview = async () => PREVIEW
      await state.startDelete()
      libraryApi.remove = async () => ({ success: true, deleted_facet_ids: [], deleted_tag_ids: [12], unlinked_files: 3 })
      await state.removeLibrary()
      assert.deepEqual(messages.at(-1), ['success', '已删除媒体库“电影”，共删除 1 个取值；3 个文件的相关标签已移除'])
      await flush()

      library.libraries = [{ ...LIBRARY, facet_ids: [] }]
      library.openDialog(1); await nextTick()
      libraryApi.remove = async () => ({ success: true, deleted_facet_ids: [], deleted_tag_ids: [] })
      state.confirmingDelete.value = true
      await state.removeLibrary()
      assert.deepEqual(messages.at(-1), ['success', '已删除媒体库“电影”'])
      await flush()
    } finally {
      stop()
      restoreCounts()
      console.error = previous.error
      libraryApi.remove = previous.remove
      libraryApi.deletePreview = previous.preview
      tagApi.getAll = async () => []
    }
  })

  await test('removing a library that only unlinked files still refreshes tag counts and stale tabs', async () => {
    const { store, tab, library, queries } = setup()
    tab.browseMode = 'all'
    library.libraries = [...library.libraries, { ...SERIES, facet_ids: [10] }]
    let tagLoads = 0
    tagApi.getAll = async () => { tagLoads++; return TAGS.map(tag => ({ ...tag })) }
    const restoreCounts = stubLibraryCounts()
    const previous = libraryApi.remove
    try {
      await store.search()
      const otherId = await store.addTab({ browseMode: 'all' })
      const other = store.tabList.find(item => item.id === otherId)
      await store.switchTab(tab.id)
      await flush()
      other.dirty = false

      // 共用维度下这个库的文件失去了取值，没有标签被删：标签计数变了，照样重取标签树；
      // 不知道已加载的哪些文件丢了取值，其余标签页过期，当前标签页立即重载
      libraryApi.remove = async () => ({ success: true, deleted_facet_ids: [], deleted_tag_ids: [], unlinked_files: 4 })
      let loads = tagLoads
      const searched = queries.length
      const result = await library.removeLibrary(1)
      await flush()
      assert.equal(result.unlinked_files, 4)
      assert.equal(tagLoads, loads + 1)
      assert.equal(other.dirty, true)
      assert.equal(queries.length > searched, true)
      assert.deepEqual(library.allLibraries.map(item => item.id), [2])

      // 旧版后端没有 unlinked_files，也没删标签：不重取
      other.dirty = false
      libraryApi.remove = async () => ({ success: true, deleted_facet_ids: [], deleted_tag_ids: [] })
      loads = tagLoads
      await library.removeLibrary(2)
      await flush()
      assert.equal(tagLoads, loads)
      assert.equal(other.dirty, false)
    } finally {
      restoreCounts()
      libraryApi.remove = previous
      tagApi.getAll = async () => []
    }
  })

  await test('scope tree marks picks, folders inside a pick and folders above one; picks collapse at once', async () => {
    // 纯函数：大小写与斜杠写法不敏感；同前缀的兄弟目录不算包含
    const roots = ['D:/Media/Movies', 'D:/Media/Shows/华语']
    assert.equal(rootState('D:/Media/Movies', roots), 'checked')
    assert.equal(rootState('d:\\media\\MOVIES\\', roots), 'checked')
    assert.equal(rootState('D:/Media/Movies/2020', roots), 'inherited')
    assert.equal(rootState('d:/media/movies/2020/春', roots), 'inherited')
    assert.equal(rootState('D:/Media', roots), 'partial')
    assert.equal(rootState('D:/Media/Shows', roots), 'partial')
    assert.equal(rootState('D:/', roots), 'partial')
    assert.equal(rootState('D:/Media/Shows/欧美', roots), 'none')
    assert.equal(rootState('D:/Media/Movies2', roots), 'none')
    assert.equal(rootState('A/movies', ['A/mov']), 'none')
    assert.equal(rootState('A/mov', ['A/movies']), 'none')
    assert.equal(rootState('A', []), 'none')
    // 还没收拢时自己被选中优先于随上级选中
    assert.equal(rootState('A/m/b', ['A/m', 'A/m/b']), 'checked')
    assert.deepEqual(outermostRoots(['A/movies/华语', 'B', 'a/Movies', 'A/movies']), ['B', 'a/Movies'])
    assert.deepEqual(outermostRoots(['A/mov', 'A/movies']), ['A/mov', 'A/movies'])

    // 弹窗：打开时就收拢；树节点的禁用与样式按当前范围现算
    const { store, library } = setup()
    store.activeTab.browseMode = 'all'
    folderApi.getTree = async () => emptyTree
    library.libraries = [{ ...LIBRARY, roots: ['A/movies/华语', 'A/movies'] }]
    library.openDialog(1)
    const { state, stop } = await setupActions('/src/components/library/LibraryDialog.vue')
    try {
      assert.deepEqual([...state.draft.roots], ['A/movies'])
      const { disabled, class: nodeClass } = state.FOLDER_PROPS
      assert.equal(disabled({ value: 'A/movies/华语' }), true)
      assert.deepEqual(nodeClass({ value: 'A/movies/华语' }), { 'is-inherited': true, 'is-partial': false })
      assert.equal(disabled({ value: 'A' }), false)
      assert.deepEqual(nodeClass({ value: 'A' }), { 'is-inherited': false, 'is-partial': true })
      assert.equal(disabled({ value: 'A/movies' }), false)
      assert.deepEqual(nodeClass({ value: 'A/movies' }), { 'is-inherited': false, 'is-partial': false })
      // 勾上工作区：里面已选的目录收进去，原来的目录变成随上级选中
      state.handleRootsChange(['A/movies', 'A'])
      assert.deepEqual([...state.draft.roots], ['A'])
      assert.equal(disabled({ value: 'A/movies' }), true)
      assert.deepEqual(nodeClass({ value: 'A' }), { 'is-inherited': false, 'is-partial': false })
      // 设置已有的库时名称不跟着范围变
      assert.equal(state.draft.name, '电影')
      await flush()
    } finally { stop() }
  })

  await test('facet chips edit in a popover: pending ones change the draft, built ones go through the tag store', async () => {
    const { store, tags, library } = setup()
    store.activeTab.browseMode = 'all'
    serveWithWriter()
    await tags.loadTags(undefined)
    tags.tags = tags.tags.map(tag => (tag.id === 10 ? { ...tag, icon: '👤' } : tag))
    folderApi.getTree = async () => emptyTree
    const restoreCounts = stubLibraryCounts()
    const previous = { update: tagApi.update, deleteMany: tagApi.deleteMany, list: libraryApi.list, error: console.error }
    library.libraries = [{ ...LIBRARY, facet_ids: [30, 10, 20] }, { ...SERIES, facet_ids: [50, 10] }]
    library.openDialog(1)
    const { state, stop } = await setupActions('/src/components/library/LibraryDialog.vue')
    try {
      console.error = () => {}
      assert.deepEqual([...state.draft.facets], [30, 10, 20])

      // 待建的维度：改名只改草稿；浮层里不再能换类型，待建的一律是分类
      state.newFacetName.value = '出品方'; state.addPendingFacet()
      const pendingKey = state.draft.facets.at(-1)
      assert.equal(typeof pendingKey, 'string')
      assert.equal(state.candidates.value.find(item => item.key === pendingKey).pending, true)
      assert.equal(state.candidates.value.find(item => item.key === pendingKey).kind, 'category')
      state.openFacetEdit(pendingKey)
      assert.equal(state.editingCandidate.value.name, '出品方')
      assert.deepEqual(state.facetEditInfo.value, { values: 0, usedBy: [], othersUsing: [] })
      await state.saveFacetEdit({ name: '导演' })
      assert.equal(state.facetEdit.error, '已经有叫“导演”的维度了，换一个名字。')
      // 与普通的顶级标签同名：与新建时一样，提示去标签面板设为维度（右键菜单只剩「设为浏览维度」）
      await state.saveFacetEdit({ name: '收藏' })
      assert.match(state.facetEdit.error, /右键/)
      assert.match(state.facetEdit.error, /设为浏览维度/)
      assert.doesNotMatch(state.facetEdit.error, /人物维度|分类维度/)
      await state.saveFacetEdit({ name: '  ' })
      assert.equal(state.facetEdit.error, '给维度起个名字。')
      // 旧调用方多带一个 kind 也不会改类型：草稿只记名字
      await state.saveFacetEdit({ name: ' 出品公司 ', kind: 'person' })
      assert.equal(state.facetEdit.key, null); assert.equal(state.facetEdit.error, '')
      assert.deepEqual(state.draft.pending.map(item => item.name), ['出品公司'])
      assert.equal('kind' in state.draft.pending[0], false)
      assert.equal(state.candidates.value.find(item => item.key === pendingKey).kind, 'category')
      assert.equal(state.nameOf(pendingKey), '出品公司')
      // 删除待建的维度：不用确认，从草稿里去掉
      state.openFacetEdit(pendingKey)
      await state.deleteEditingFacet()
      assert.equal(state.draft.pending.length, 0)
      assert.deepEqual([...state.draft.facets], [30, 10, 20])
      assert.equal(state.facetEdit.key, null)

      // 已建成的维度：浮层里的参数
      state.openFacetEdit(10)
      assert.deepEqual(state.facetEditInfo.value, { values: 2, usedBy: ['电影', '剧集'], othersUsing: ['剧集'] })
      // 浮层里不再有类型切换（以前人物改分类会走标签接口并换默认图标）：名字没变就直接关上，不发请求
      const updates = []
      tagApi.update = async (id, body) => { updates.push([id, body]); return { ...tags.tagMap.get(id), ...body } }
      await state.saveFacetEdit({ name: '导演' })
      assert.equal(updates.length, 0)
      assert.equal(state.facetEdit.key, null)
      // 已有的人物维度改名：请求只带名字，类型仍是人物，默认图标不动
      state.openFacetEdit(10)
      await state.saveFacetEdit({ name: '监制' })
      assert.deepEqual(updates, [[10, { name: '监制' }]])
      assert.equal(state.facetEdit.key, null)
      assert.equal(tags.tagMap.get(10).name, '监制')
      assert.equal(tags.tagMap.get(10).facet_kind, 'person'); assert.equal(tags.tagMap.get(10).icon, '👤')
      // 旧调用方多带一个 kind：照样只发名字
      state.openFacetEdit(20)
      await state.saveFacetEdit({ name: '主演', kind: 'category' })
      assert.deepEqual(updates.at(-1), [20, { name: '主演' }])
      assert.equal(tags.tagMap.get(20).facet_kind, 'person')
      // 什么都没改：直接关上，不发请求
      state.openFacetEdit(30)
      await state.saveFacetEdit({ name: '类型' })
      assert.equal(updates.length, 2); assert.equal(state.facetEdit.key, null)
      // 同级重名：后端 409 的原因显示在浮层里，浮层不关
      tagApi.update = async () => { throw { response: { status: 409, data: { detail: '同一父标签下已有同名标签' } } } }
      state.openFacetEdit(30)
      await state.saveFacetEdit({ name: '收藏' })
      assert.equal(state.facetEdit.error, '同一父标签下已有同名标签')
      assert.equal(state.facetEdit.key, 30); assert.equal(state.facetEdit.busy, false)
      // 再点同一枚芯片的编辑按钮：收起
      state.openFacetEdit(30)
      assert.equal(state.facetEdit.key, null)

      // 删除已建成的维度：连同取值走批量删除，草稿里去掉，库清单重取，过滤条件里的被删标签去掉
      let deleted, lists = 0
      tagApi.deleteMany = async (ids, mode) => { deleted = [ids, mode]; return { success: true, deleted_ids: [20, 21] } }
      tagApi.getAll = async () => [...TAGS, WATCHED, ...WRITER].filter(tag => ![20, 21].includes(tag.id)).map(tag => ({ ...tag }))
      libraryApi.list = async () => { lists++; return [{ ...LIBRARY, facet_ids: [30, 10] }, { ...SERIES, facet_ids: [50, 10] }] }
      store.activeTab.searchQuery = { tags: [21, 40] }
      state.openFacetEdit(20)
      await state.deleteEditingFacet()
      await flush()
      assert.deepEqual(deleted, [[20], 'descendants'])
      assert.deepEqual([...state.draft.facets], [30, 10])
      assert.equal(lists, 1)
      assert.deepEqual(library.libraryById(1).facet_ids, [30, 10])
      assert.equal(tags.tagMap.has(20), false)
      assert.deepEqual([...store.activeTab.searchQuery.tags], [40])
      assert.deepEqual(messages.at(-1), ['success', '已删除维度“主演”'])
      assert.equal(state.facetEdit.key, null)

      // 删除失败：原因留在浮层里，草稿不变
      tagApi.deleteMany = async () => { throw { response: { status: 404, data: { detail: '标签不存在' } } } }
      state.openFacetEdit(30)
      await state.deleteEditingFacet()
      assert.equal(state.facetEdit.error, '标签不存在')
      assert.equal(state.facetEdit.key, 30)
      assert.deepEqual([...state.draft.facets], [30, 10])
      // 关上弹窗：浮层随之收起
      library.closeDialog(); await nextTick()
      assert.equal(state.facetEdit.key, null)
      await flush()
    } finally {
      stop()
      restoreCounts()
      console.error = previous.error
      tagApi.update = previous.update
      tagApi.deleteMany = previous.deleteMany
      libraryApi.list = previous.list
      tagApi.getAll = async () => []
    }
  })

  await test('facet edit popover drafts from its facet and confirms before deleting a built one', async () => {
    const props = reactive({
      visible: true, anchor: null, facetKey: 10, name: '导演', multi: true, pending: false,
      valueCount: 2, usedBy: ['电影', '剧集'], othersUsing: ['剧集'], busy: false, error: '',
    })
    const { state, emitted, stop } = await setupActions('/src/components/library/FacetEditPopover.vue', props)
    try {
      // 浮层只改名与删除：没有类型草稿
      assert.equal(state.draftName.value, '导演'); assert.equal(state.draftKind, undefined)
      assert.equal(state.meta.value, '取值 2 · 用于 电影、剧集')
      state.askRemove()
      assert.equal(state.confirming.value, true)
      assert.equal(state.confirmText.value,
        '删除维度“导演”及其 2 个取值？文件上的这些标签随之移除，文件本身不动。媒体库「剧集」也在用它，会一并失去这个维度。')
      assert.equal(emitted.length, 0)
      props.othersUsing = ['剧集', '纪录片', '动画', '综艺']
      assert.match(state.confirmText.value, /「剧集」「纪录片」「动画」等 4 个媒体库也在用它/)

      // 换成待建的维度：回到编辑态，没有参数行，删除不用确认
      Object.assign(props, { facetKey: 'new:1', name: '出品方', pending: true, valueCount: 0, usedBy: [], othersUsing: [] })
      await nextTick()
      assert.equal(state.confirming.value, false)
      assert.equal(state.draftName.value, '出品方')
      assert.equal(state.meta.value, '')
      state.askRemove()
      assert.deepEqual(emitted.at(-1), ['remove'])
      state.draftName.value = '出品公司'
      state.submit()
      // 保存带名字与取值能否交叉，不再带类型
      assert.deepEqual(emitted.at(-1), ['save', { name: '出品公司', multi: true }])

      // 点浮层外面时请求关闭；点在浮层里、或点到某枚芯片的编辑按钮（交给父组件换维度）不关；进行中不关
      const pointAt = hit => ({ target: { closest: selector => (selector === hit ? {} : null) } })
      const count = emitted.length
      state.handleOutsidePointerDown(pointAt('.facet-edit-popper'))
      state.handleOutsidePointerDown(pointAt('.facet-edit-btn'))
      assert.equal(emitted.length, count)
      props.busy = true
      state.handleOutsidePointerDown(pointAt(null)); state.submit()
      assert.equal(emitted.length, count)
      props.busy = false
      state.handleOutsidePointerDown(pointAt(null))
      assert.deepEqual(emitted.at(-1), ['close'])
    } finally { stop() }
  })

  await test('facet edit popover counts files with several values before switching to single-value', async () => {
    const props = reactive({
      visible: true, anchor: null, facetKey: 10, name: '导演', multi: true, pending: false,
      valueCount: 2, usedBy: [], othersUsing: [], busy: false, error: '',
    })
    const previous = tagApi.getMultiValueFiles
    const asked = [], answers = new Map()
    tagApi.getMultiValueFiles = id => {
      asked.push(id)
      return new Promise((resolve, reject) => answers.set(asked.length, { resolve, reject }))
    }
    const { state, emitted, stop } = await setupActions('/src/components/library/FacetEditPopover.vue', props)
    try {
      // 可交叉：不发请求，没有提示
      assert.equal(state.draftMulti.value, true)
      assert.equal(state.modeHint.value, '一个文件可以同时有多个取值，如演员')
      assert.equal(state.conflictText.value, '')
      assert.deepEqual(asked, [])
      // 切到不可交叉：问后端有多少文件已经带着多个取值
      state.draftMulti.value = false; await nextTick()
      assert.deepEqual(asked, [10])
      assert.equal(state.modeHint.value, '一个文件只有一个取值，新加的会替换原有的')
      answers.get(1).resolve({ files: 3 }); await flush()
      assert.equal(state.conflictText.value,
        '有 3 个文件在这个维度下不止一个取值。改为不可交叉后不会自动去掉，给它们再添加时会替换成新选的那个。')
      state.submit()
      assert.deepEqual(emitted.at(-1), ['save', { name: '导演', multi: false }])
      // 切回可交叉：提示消失
      state.draftMulti.value = true; await nextTick()
      assert.equal(state.conflictText.value, '')

      // 换到另一个已是不可交叉的维度：起草即按它的设置，晚到的旧响应不写回
      Object.assign(props, { facetKey: 20, name: '演员', multi: false }); await nextTick()
      assert.equal(state.draftMulti.value, false)
      assert.equal(asked.at(-1), 20)
      const stale = asked.length
      Object.assign(props, { facetKey: 30, name: '类型' }); await nextTick()
      assert.equal(asked.at(-1), 30)
      answers.get(stale).resolve({ files: 9 }); await flush()
      assert.equal(state.conflictText.value, '')
      // 0 个文件不提示；请求失败静默不提示
      answers.get(asked.length).resolve({ files: 0 }); await flush()
      assert.equal(state.conflictText.value, '')
      Object.assign(props, { facetKey: 20, name: '演员' }); await nextTick()
      answers.get(asked.length).reject(new Error('offline')); await flush()
      assert.equal(state.conflictText.value, '')

      // 待建的维度：照样能切换，但不发请求
      const count = asked.length
      Object.assign(props, { facetKey: 'new:1', name: '年代', pending: true, multi: true }); await nextTick()
      state.draftMulti.value = false; await nextTick()
      assert.equal(asked.length, count)
      state.submit()
      assert.deepEqual(emitted.at(-1), ['save', { name: '年代', multi: false }])
    } finally { stop(); tagApi.getMultiValueFiles = previous }
  })

  // ── 整理浏览维度的历史数据（工具菜单） ──

  const NO_ISSUES = { facet_links: 0, deep_tags: 0, deep_links: 0, facet_link_samples: [], deep_tag_samples: [] }
  // 以前末尾还有一句「回到工作区视角后在标签面板选『仅本标签』再点这个维度」：
  // 媒体库与工作区分开浏览后工作区视角不列维度，这条路走不通，说明里不再写
  const LINKS_PARAGRAPH = '有 15 条文件关联直接挂在维度上（「演员」12 条、「类型」3 条）。'
    + '维度本身不能加给文件，这些关联会被移除；文件本身和它带的取值不受影响。'
  const DEEP_PARAGRAPH = '有 2 个标签挂在取值下面（「类型 › 动作 › 枪战」、「类型 › 动作 › 巷战」），带着 3 条文件关联。'
    + '维度下只有一层取值，它们会并入所属的取值：文件改挂到取值上，这些子标签连同颜色、图标和描述一起删除。'
    + '想保留某个子标签，可以取消，在标签面板里编辑它，把父标签改成别的标签或「无（顶级标签）」之后再来整理。'
  const LAST_PARAGRAPH = '整理后媒体库里各取值的数量不变。这一步不能撤销。'
  const LINK_ISSUES = {
    ...NO_ISSUES, facet_links: 15,
    facet_link_samples: [{ name: '演员', count: 12 }, { name: '类型', count: 3 }],
  }
  const DEEP_ISSUES = {
    ...NO_ISSUES, deep_tags: 2, deep_links: 3,
    deep_tag_samples: [{ name: '类型 › 动作 › 枪战', count: 2 }, { name: '类型 › 动作 › 巷战', count: 1 }],
  }
  const BOTH_ISSUES = {
    ...DEEP_ISSUES, facet_links: LINK_ISSUES.facet_links, facet_link_samples: LINK_ISSUES.facet_link_samples,
  }

  await test('facet tidy wording lists only what exists', async () => {
    assert.equal(hasFacetIssues(NO_ISSUES), false)
    assert.equal(hasFacetIssues({ ...NO_ISSUES, facet_links: 1 }), true)
    assert.equal(hasFacetIssues({ ...NO_ISSUES, deep_tags: 1 }), true)

    // 只有挂在维度上的关联：这一段加结尾段，不提子标签
    const linksOnly = describeFacetIssues(LINK_ISSUES)
    assert.deepEqual(linksOnly, [LINKS_PARAGRAPH, LAST_PARAGRAPH])
    assert.equal(linksOnly.some(line => line.includes('挂在取值下面')), false)
    // 只有子标签：不提维度上的关联，写明想保留时怎么办
    const deepOnly = describeFacetIssues(DEEP_ISSUES)
    assert.deepEqual(deepOnly, [DEEP_PARAGRAPH, LAST_PARAGRAPH])
    assert.match(deepOnly[0], /想保留某个子标签/)
    // 两类都有：三段，最后一段总是写明不能撤销
    const both = describeFacetIssues(BOTH_ISSUES)
    assert.deepEqual(both, [LINKS_PARAGRAPH, DEEP_PARAGRAPH, LAST_PARAGRAPH])
    assert.match(both.at(-1), /不能撤销/)

    // 示例没有列全才带「等」：维度看各示例的条数之和，子标签看示例的个数
    assert.match(describeFacetIssues({ ...LINK_ISSUES, facet_links: 16 })[0], /^有 16 条文件关联直接挂在维度上（「演员」12 条、「类型」3 条等）。/)
    assert.match(describeFacetIssues({ ...DEEP_ISSUES, deep_tags: 7, deep_links: 9 })[0], /^有 7 个标签挂在取值下面（「类型 › 动作 › 枪战」、「类型 › 动作 › 巷战」等），带着 9 条文件关联。/)
    // 没带示例时不留一对空括号
    assert.match(describeFacetIssues({ ...NO_ISSUES, facet_links: 2 })[0], /^有 2 条文件关联直接挂在维度上。/)
    assert.match(describeFacetIssues({ ...NO_ISSUES, deep_tags: 1 })[0], /^有 1 个标签挂在取值下面，带着 0 条文件关联。/)

    // 完成提示只写实际处理了的部分
    const done = { facet_links_removed: 0, deep_tags_merged: 0, deep_links_moved: 0, merged: [] }
    assert.equal(describeFacetTidy(done), '没有需要整理的数据')
    assert.equal(
      describeFacetTidy({ ...done, facet_links_removed: 15, deep_tags_merged: 2, deep_links_moved: 3 }),
      '整理完成：移除了 15 条挂在维度上的文件关联，2 个子标签并入了所属取值（3 条文件关联改挂过去）'
    )
    assert.equal(describeFacetTidy({ ...done, facet_links_removed: 15 }), '整理完成：移除了 15 条挂在维度上的文件关联')
    const deepDone = describeFacetTidy({ ...done, deep_tags_merged: 2, deep_links_moved: 3 })
    assert.equal(deepDone, '整理完成：2 个子标签并入了所属取值（3 条文件关联改挂过去）')
    assert.equal(deepDone.includes('挂在维度上'), false)
    // 并入的子标签都没挂文件：不写「0 条改挂过去」
    assert.equal(describeFacetTidy({ ...done, deep_tags_merged: 2 }), '整理完成：2 个子标签并入了所属取值')
  })

  await test('tidyFacets remaps filters and conditions, then reloads tags and tabs', async () => {
    const { store, tab, tags, library, queries } = setup({ facetId: 10, valueId: 11, conds: [32] })
    const previousTidy = tagApi.tidyFacets
    let tagLoads = 0
    let tree = TAGS
    // 切换标签页会按各自的范围重取标签树，所以从一开始就让桩返回整棵树
    tagApi.getAll = async () => { tagLoads++; return tree.map(tag => ({ ...tag })) }
    try {
      await store.search()
      assert.deepEqual(queries.at(-1).tag_groups, [[11], [32]])
      // 另开一个工作区标签页，过滤条件里带着取值下面的子标签「文艺片」，然后切回媒体库标签页
      const otherId = await store.addTab({ browseMode: 'all' })
      const other = store.tabList.find(item => item.id === otherId)
      other.searchQuery = { tags: [32, 40] }
      await store.switchTab(tab.id)
      assert.equal(store.activeTabId, tab.id); assert.equal(tags.loadedRoot, '')
      other.dirty = false

      // 后端把「文艺片」并入了所属的取值「剧情」
      let calls = 0
      tagApi.tidyFacets = async () => {
        calls++
        return { facet_links_removed: 1, deep_tags_merged: 1, deep_links_moved: 2, merged: [[32, 31]] }
      }
      tree = TAGS.filter(tag => tag.id !== 32)
      let loads = tagLoads, count = queries.length, revision = library.revision
      const result = await library.tidyFacets()
      assert.equal(calls, 1); assert.equal(result.deep_tags_merged, 1)
      // 后台标签页：过滤条件改指到取值，标记过期，此刻不发请求
      assert.deepEqual([...other.searchQuery.tags], [31, 40])
      assert.equal(other.dirty, true)
      // 当前标签页：附加条件跟到取值上（没有被丢掉），立即按新条件重载一次
      assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: 10, valueId: 11, conds: [31], unsorted: false })
      assert.equal(queries.length, count + 1)
      assert.deepEqual(queries.at(-1).tag_groups, [[11], [31]])
      // 标签树重取，墙与计数过期
      assert.equal(tags.tagMap.has(32), false)
      assert.equal(tagLoads, loads + 1)
      assert.equal(library.revision > revision, true)

      // 返回全 0（请求被自动重发、数据已由前一次整理完）：照样重取标签并重载当前标签页
      tagApi.tidyFacets = async () => ({ facet_links_removed: 0, deep_tags_merged: 0, deep_links_moved: 0, merged: [] })
      loads = tagLoads; count = queries.length; revision = library.revision
      other.dirty = false
      await library.tidyFacets()
      assert.equal(tagLoads, loads + 1); assert.equal(queries.length, count + 1)
      assert.equal(library.revision > revision, true); assert.equal(other.dirty, true)
      assert.deepEqual(tab.library.conds, [31])

      // 接口失败：异常交给调用方，什么都不改
      tagApi.tidyFacets = async () => { throw new Error('boom') }
      loads = tagLoads; count = queries.length; revision = library.revision
      other.dirty = false
      await assert.rejects(() => library.tidyFacets(), /boom/)
      assert.equal(tagLoads, loads); assert.equal(queries.length, count)
      assert.equal(library.revision, revision); assert.equal(other.dirty, false)
      assert.deepEqual(tab.library.conds, [31])
      assert.deepEqual([...other.searchQuery.tags], [31, 40])
      assert.equal(tags.tagMap.has(31), true)

      // 切到后台标签页：它是工作区视角，媒体库与工作区分开浏览，改指后的取值「剧情」不再参与过滤，
      // 条件与标签面板的选中里都清掉，只按普通标签「收藏」查（以前会按 [31, 40] 查并选中取值）
      other.dirty = true
      await store.switchTab(otherId)
      assert.deepEqual(queries.at(-1).tags, [40])
      assert.equal(queries.at(-1).root, 'A')
      assert.deepEqual([...tags.selectedTagIds], [40])
      assert.deepEqual([...other.searchQuery.tags], [40])
    } finally {
      tagApi.tidyFacets = previousTidy
      tagApi.getAll = async () => []
    }
  })

  await test('tools menu checks first, asks before tidying and reports what was done', async () => {
    const { store, tags, library } = setup({ facetId: 10, valueId: 11 })
    await store.search()
    // 入口在「工具」菜单里、「系统」分组之前
    const menu = await setupActions('/src/components/AppMenuBar.vue')
    const tools = menu.state.menus.value.find(group => group.label === '工具').items
    const entry = tools.findIndex(item => item.command === 'tools:tidy-facets')
    assert.equal(tools[entry].label, '整理浏览维度数据…'); assert.equal(!!tools[entry].disabled, false)
    assert.equal(entry < tools.findIndex(item => item.divided), true)
    menu.stop()

    const { state, stop } = await setupActions('/src/views/MainLayout.vue')
    const previous = {
      confirm: ElMessageBox.confirm, issues: tagApi.facetIssues, tidy: tagApi.tidyFacets, error: console.error,
    }
    let issues = NO_ISSUES, tidied = 0, asked = []
    try {
      console.error = () => {}
      tagApi.getAll = async () => TAGS.map(tag => ({ ...tag }))
      tagApi.facetIssues = async () => issues
      tagApi.tidyFacets = async () => {
        tidied++
        return { facet_links_removed: 15, deep_tags_merged: 2, deep_links_moved: 3, merged: [] }
      }
      ElMessageBox.confirm = async (...args) => { asked.push(args); throw new Error('cancel') }

      // 没有违规数据：不弹确认框，也不调整理接口
      await state.runFacetTidy()
      assert.deepEqual(messages.at(-1), ['success', '没有需要整理的数据'])
      assert.equal(asked.length, 0); assert.equal(tidied, 0)

      // 检查失败：只提示，不往下走
      tagApi.facetIssues = async () => { throw new Error('offline') }
      await state.runFacetTidy()
      assert.deepEqual(messages.at(-1), ['error', '检查浏览维度数据失败，请稍后重试'])
      assert.equal(asked.length, 0); assert.equal(tidied, 0)

      // 有违规数据：确认框分段列出，点取消就什么都不做
      tagApi.facetIssues = async () => issues
      issues = BOTH_ISSUES
      const shown = messages.length, revision = library.revision
      await state.runFacetTidy()
      assert.equal(asked.length, 1)
      const [body, title, options] = asked[0]
      assert.equal(title, '整理浏览维度数据')
      assert.equal(options.confirmButtonText, '整理'); assert.equal(options.cancelButtonText, '取消')
      assert.equal(body.type, 'div')
      assert.deepEqual(body.children.map(node => node.type), ['p', 'p', 'p'])
      assert.deepEqual(body.children.map(node => node.children), [LINKS_PARAGRAPH, DEEP_PARAGRAPH, LAST_PARAGRAPH])
      assert.equal(tidied, 0); assert.equal(messages.length, shown); assert.equal(library.revision, revision)

      // 点了「整理」：从菜单命令进来，调一次整理接口并报出实际处理的数量
      ElMessageBox.confirm = async () => 'confirm'
      state.handleMenuCommand('tools:tidy-facets')
      // 进行中再点一次菜单：不重复发起
      state.handleMenuCommand('tools:tidy-facets')
      await flush(); await flush()
      assert.equal(tidied, 1)
      assert.deepEqual(messages.at(-1), [
        'success', '整理完成：移除了 15 条挂在维度上的文件关联，2 个子标签并入了所属取值（3 条文件关联改挂过去）',
      ])
      assert.equal(library.revision > revision, true)
      assert.equal(tags.tagMap.size, TAGS.length)

      // 整理接口失败：不断言数据有没有改动，只请用户再试一次；之后还能再次发起
      tagApi.tidyFacets = async () => { tidied++; throw new Error('timeout') }
      await state.runFacetTidy()
      assert.equal(tidied, 2)
      assert.deepEqual(messages.at(-1), ['error', '整理没有完成，请稍后再试一次'])
    } finally {
      stop()
      console.error = previous.error
      ElMessageBox.confirm = previous.confirm
      tagApi.facetIssues = previous.issues
      tagApi.tidyFacets = previous.tidy
      tagApi.getAll = async () => []
    }
  })


  // ── 媒体库与工作区分开浏览：工作区视角不显示浏览维度及其取值 ──

  // 取值「文艺片」下面再挂一层历史子标签，用来看「后代」也算媒体库的标签
  const ROAD = { id: 33, name: '公路片', parent_id: 32, file_count: 0, created_at: '', color: '#6366f1' }
  const serveLibraryTree = (...extra) => { tagApi.getAll = async () => [...TAGS, WATCHED, ...extra].map(tag => ({ ...tag })) }
  const byId = (a, b) => a - b

  await test('workspace view: the tag store marks every facet with its whole subtree as library tags', async () => {
    const tags = useTagStore()
    // 标签树还没到：一个都认不出来，原样返回
    assert.equal(tags.libraryTagIds.size, 0)
    assert.deepEqual(tags.withoutLibraryTags([31, 40]), [31, 40])
    tags.tags = [...TAGS, WATCHED, ROAD].map(tag => ({ ...tag }))
    assert.deepEqual([...tags.libraryTagIds].sort(byId), [10, 11, 12, 20, 21, 30, 31, 32, 33])
    assert.deepEqual(tags.workspaceTags.map(tag => tag.id), [40, 41])
    assert.deepEqual(ids(tags.workspaceTagTree), [40])
    // 保持原有先后；标签树里没有的 id（别的工作区的标签）不当成媒体库的
    assert.deepEqual(tags.withoutLibraryTags([33, 41, 10, 40, 999, 31]), [41, 40, 999])
    // 纯函数与 store 的判定一致
    for (const tag of tags.tags) assert.equal(isLibraryTag(tag, tags.tagMap), tags.libraryTagIds.has(tag.id), tag.name)
    // 普通标签刚设为维度：连同子标签一起归到媒体库一边
    tags.tags = tags.tags.map(tag => (tag.id === 40 ? { ...tag, facet_kind: 'category' } : tag))
    assert.equal(tags.libraryTagIds.has(40) && tags.libraryTagIds.has(41), true)
    assert.deepEqual(tags.workspaceTags, [])
    assert.deepEqual(tags.workspaceTagTree, [])
  })

  await test('workspace tabs never filter by library tags and drop them from their saved conditions', async () => {
    const { store, tags, tab, queries } = setup()
    tab.browseMode = 'all'; tab.library = defaultLibraryView()
    // 以前在工作区里点过的取值「剧情」还留在条件里
    tab.searchQuery = { tags: [31, 40] }
    tags.selectedTagIds = new Set([31, 40])
    await store.search()
    assert.deepEqual(queries.at(-1).tags, [40])
    assert.deepEqual([...tab.searchQuery.tags], [40])
    assert.deepEqual([...tags.selectedTagIds], [40])
    // 重载同样只按普通标签查
    tab.searchQuery = { ...tab.searchQuery, tags: [11, 40] }
    await store.reloadCurrentView()
    assert.deepEqual(queries.at(-1).tags, [40])
    assert.deepEqual([...tab.searchQuery.tags], [40])

    // 目录模式：条件里只剩取值时不算有筛选，走目录内容而不是递归搜索
    const folders = []
    folderApi.getContents = async path => { folders.push(path); return { files: [], dirs: [], total: 0, has_more: false } }
    tab.browseMode = 'explorer'; tab.currentFolderPath = 'A/sub'
    tab.searchQuery = { ...tab.searchQuery, tags: [31] }
    const count = queries.length
    await store.reloadCurrentView()
    assert.equal(queries.length, count)
    assert.deepEqual(folders, ['A/sub'])
    assert.deepEqual([...tab.searchQuery.tags], [])
    // 按标签过滤时剔掉媒体库的标签；什么都不剩就等于取消标签过滤，回到目录内容
    await store.filterByTags([31, 32])
    assert.equal(queries.length, count)
    assert.deepEqual(folders, ['A/sub', 'A/sub'])
    await store.filterByTags([31, 40])
    assert.deepEqual(queries.at(-1).tags, [40])
    assert.equal(queries.at(-1).root, 'A/sub')
  })

  await test('a workspace tab re-queries once the tag tree shows its saved condition is a library value', async () => {
    const { store, tags, tab, queries } = setup()
    tab.browseMode = 'all'; tab.library = defaultLibraryView()
    // 冷启动：第一次查询早于标签树，认不出取值，只能原样带上
    tags.tags = []
    tab.searchQuery = { tags: [31, 40] }
    await store.search()
    assert.deepEqual(queries.at(-1).tags, [31, 40])
    const count = queries.length
    // 标签树到了：条件与选中里清掉取值，按干净的条件再查一次
    tags.tags = TAGS.map(tag => ({ ...tag }))
    await flush(); await flush()
    assert.equal(queries.length, count + 1)
    assert.deepEqual(queries.at(-1).tags, [40])
    assert.deepEqual([...tab.searchQuery.tags], [40])
    // 标签树再变一次（条件已经干净）：不再重查
    tags.tags = [...tags.tags, { ...WATCHED }]
    await flush(); await flush()
    assert.equal(queries.length, count + 1)
  })

  await test('switching to a workspace tab restores only workspace tags; library tabs keep their position', async () => {
    const { store, tags, tab, queries } = setup({ facetId: 30, valueId: 31, conds: [11] })
    serveLibraryTree()
    try {
      await store.search()
      assert.deepEqual(queries.at(-1).tag_groups, [[31, 32], [11]])
      const otherId = await store.addTab({ browseMode: 'all' })
      const other = store.tabList.find(item => item.id === otherId)
      await store.switchTab(tab.id)
      other.searchQuery = { tags: [31, 40] }
      other.dirty = true
      await store.switchTab(otherId)
      assert.deepEqual([...tags.selectedTagIds], [40])
      assert.deepEqual(queries.at(-1).tags, [40])
      assert.deepEqual([...other.searchQuery.tags], [40])
      // 切回媒体库标签页：位置与条件原样，查询照旧按位置组
      tab.dirty = true
      await store.switchTab(tab.id)
      assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: 30, valueId: 31, conds: [11], unsorted: false })
      assert.deepEqual(queries.at(-1).tag_groups, [[31, 32], [11]])
      assert.equal(queries.at(-1).tags, undefined)
    } finally { tagApi.getAll = async () => [] }
  })

  await test('detail panel hides library tags in the workspace view but keeps them on save', async () => {
    const { store, tags, tab } = setup()
    tab.browseMode = 'all'; tab.library = defaultLibraryView()
    tags.tags = [...TAGS, WATCHED].map(tag => ({ ...tag }))
    tags.reloadTags = async () => {}
    store.activeTab.files = [{ id: 7, name: 'c.mp4', path: 'A/c.mp4', size: 1, type: 'video', tag_ids: [31, 40] }]
    store.selectFile(7)
    const previous = fileApi.updateTags, previousMediaInfo = fileApi.getMediaInfo
    fileApi.getMediaInfo = async id => ({ file_id: id })
    const { state, stop } = await setupActions('/src/views/DetailPanel.vue')
    try {
      const submitted = []
      fileApi.updateTags = async (id, update) => { submitted.push([id, update.mode, [...update.tag_ids]]) }
      // 工作区视角：标签区与弹窗都不列维度、取值
      assert.deepEqual(state.fileTags.value.map(tag => tag.id), [40])
      state.openTagDialog()
      assert.deepEqual(state.dialogTags.value.map(tag => tag.id).sort(byId), [40, 41])
      assert.deepEqual([...state.selectedTagIds.value], [40])
      // 取消勾选「收藏」后保存：只提交去掉的这一个，弹窗里看不见的取值不受影响
      state.selectedTagIds.value = []
      await state.saveTags()
      assert.deepEqual(submitted.splice(0), [[7, 'remove', [40]]])
      assert.deepEqual(store.activeTab.files[0].tag_ids, [31])

      // 媒体库视角（媒体信息区「其他标签」打开的同一个弹窗）：维度与取值一律不列，
      // 取值在媒体信息区按维度添加；没有改动时不提交
      tab.browseMode = 'library'; tab.library = { ...defaultLibraryView(), libraryId: 1 }
      store.activeTab.files[0].tag_ids = [31, 40]
      assert.deepEqual(state.fileTags.value.map(tag => tag.id), [31, 40])
      state.openTagDialog()
      assert.equal(state.dialogFilePath.value, 'A/c.mp4')
      assert.deepEqual(state.dialogTags.value.map(tag => tag.id).sort(byId), [40, 41])
      assert.deepEqual([...state.selectedTagIds.value], [40])
      await state.saveTags()
      assert.deepEqual(submitted, []); assert.deepEqual(store.activeTab.files[0].tag_ids, [31, 40])
      // 弹窗开着时别处加的标签（手里的清单不知道）不会被保存去掉：只提交差别
      state.openTagDialog(); state.selectedTagIds.value = [40, 41]
      fileApi.updateTags = async (id, update) => { submitted.push([id, update.mode, [...update.tag_ids]]); return { success: true, tag_ids: [31, 40, 41, 77] } }
      await state.saveTags()
      assert.deepEqual(submitted, [[7, 'add', [41]]])
      await flush()
    } finally { stop(); fileApi.updateTags = previous; fileApi.getMediaInfo = previousMediaInfo }
  })

  await test('detail panel in a library lists only tags of the file workspace and global ones, keeping the rest on save', async () => {
    const { store, tags, tab, app, library } = setup()
    app.workspaces = ['A', 'B']
    // 共用判定：全局标签、文件所在工作区（含嵌套的上级工作区）的标签不算外工作区；不认识的标签也不算
    assert.equal(isOutsideFileWorkspace({ workspace: 'B' }, 'A\\movies\\c.mp4'), true)
    assert.equal(isOutsideFileWorkspace({ workspace: 'a/' }, 'A\\movies\\c.mp4'), false)
    assert.equal(isOutsideFileWorkspace({ workspace: 'A/movies' }, 'A/movies/c.mp4'), false)
    assert.equal(isOutsideFileWorkspace({ workspace: 'A/mov' }, 'A/movies/c.mp4'), true)
    assert.equal(isOutsideFileWorkspace({ workspace: null }, 'A/c.mp4'), false)
    assert.equal(isOutsideFileWorkspace({ workspace: 'A' }, ''), true)
    assert.equal(isOutsideFileWorkspace(undefined, 'A/c.mp4'), false)
    // 媒体库视角下 tagStore 装着全部工作区的标签：A、B 两个工作区各一个，另有一个全局标签
    const OWN = { id: 60, name: 'A 的标签', parent_id: null, workspace: 'A', file_count: 0, created_at: '', color: '#6366f1' }
    const FOREIGN = { id: 61, name: 'B 的标签', parent_id: null, workspace: 'B', file_count: 0, created_at: '', color: '#6366f1' }
    const NESTED = { id: 62, name: 'A 的子标签', parent_id: 60, workspace: 'A', file_count: 0, created_at: '', color: '#6366f1' }
    tags.tags = [...TAGS, WATCHED, OWN, FOREIGN, NESTED].map(tag => ({ ...tag }))
    tags.reloadTags = async () => {}
    // 文件挂着：取值（31）、全局标签（40）、本工作区标签（60）、别的工作区的标签（61，历史数据）、tagStore 里没有的 99
    store.activeTab.files = [{ id: 7, name: 'c.mp4', path: 'A\\movies\\c.mp4', size: 1, type: 'video', tag_ids: [31, 40, 60, 61, 99] }]
    store.selectFile(7)
    const previous = fileApi.updateTags, previousMediaInfo = fileApi.getMediaInfo
    fileApi.getMediaInfo = async id => ({ file_id: id })
    const { state, stop } = await setupActions('/src/views/DetailPanel.vue')
    try {
      const submitted = []
      fileApi.updateTags = async (id, update) => { submitted.push([id, update.mode, [...update.tag_ids]]) }
      assert.equal(tab.browseMode, 'library')
      state.openTagDialog()
      // 路径分隔符、大小写不影响判断；B 工作区的标签与维度、取值都不列
      assert.deepEqual(state.dialogTags.value.map(tag => tag.id).sort(byId), [40, 41, 60, 62])
      // tagStore 里没有的 id 不算隐藏：照旧留在勾选里，由用户的选择决定
      assert.deepEqual([...state.selectedTagIds.value], [40, 60, 99])
      // 媒体信息区的「其他标签」一行与弹窗同一口径：别的工作区的 61 不列，弹窗里能改的才在行里出现
      const meta = await setupActions('/src/components/library/LibraryMetaSection.vue', {
        file: store.activeTab.files[0], library: library.allLibraries[0], selectedCount: 1,
      })
      try {
        const rowIds = meta.state.otherTags.value.map(item => item.tag.id)
        assert.deepEqual(rowIds, [40, 60])
        const dialogIds = new Set(state.dialogTags.value.map(tag => tag.id))
        assert.equal(rowIds.every(id => dialogIds.has(id)), true)
      } finally { meta.stop() }
      // 取消「收藏」、勾上「A 的子标签」：没列出的 31、61 不受影响
      state.selectedTagIds.value = [60, 99, 62]
      await state.saveTags()
      assert.deepEqual(submitted, [[7, 'add', [62]], [7, 'remove', [40]]])

      // 工作区视角：tagStore 里本来就只有本工作区与全局的标签，不再按路径筛
      tab.browseMode = 'all'; tab.library = defaultLibraryView()
      store.activeTab.files = [{ id: 8, name: 'd.mp4', path: 'A/d.mp4', size: 1, type: 'video', tag_ids: [40, 61] }]
      store.selectFile(8); await nextTick()
      state.openTagDialog()
      assert.equal(state.dialogFilePath.value, null)
      assert.deepEqual(state.dialogTags.value.map(tag => tag.id).sort(byId), [40, 41, 60, 61, 62])
      await flush()
    } finally { stop(); fileApi.updateTags = previous; fileApi.getMediaInfo = previousMediaInfo }
  })

  await test('batch tag dialog leaves library tags out in the workspace view', async () => {
    const { store, tags, tab } = setup()
    tab.browseMode = 'all'; tab.library = defaultLibraryView()
    tags.tags = [...TAGS, WATCHED, ROAD].map(tag => ({ ...tag }))
    fileApi.search = async () => ({
      files: [
        { id: 1, name: 'a.mp4', type: 'video', tag_ids: [31, 40] },
        { id: 2, name: 'b.mp4', type: 'video', tag_ids: [11, 33, 40, 41] },
      ],
      total: 2, has_more: false,
    })
    await store.search()
    store.selectFile(1); store.selectFile(2, true)
    const { state, stop } = await setupActions('/src/components/BatchOperations.vue')
    try {
      state.openAddTags()
      assert.equal(state.showAddTagsDialog.value, true)
      assert.deepEqual(state.assignableTags.value.map(tag => tag.id).sort(byId), [40, 41])
      // 已有标签与覆盖数只算普通标签：取值不列，也就不会从这里被移除
      assert.deepEqual(state.aggregatedTags.value.map(item => [item.tag.id, item.count]).sort((a, b) => a[0] - b[0]), [[40, 2], [41, 1]])
      state.showAddTagsDialog.value = false

      // 媒体库视角：仍然只排除维度本身
      tab.browseMode = 'library'; tab.library = { ...defaultLibraryView(), libraryId: 1 }
      state.openAddTags()
      assert.deepEqual(state.assignableTags.value.map(tag => tag.id).sort(byId), [11, 12, 21, 31, 32, 33, 40, 41])
      assert.deepEqual(state.aggregatedTags.value.map(item => item.tag.id).sort(byId), [11, 31, 33, 40, 41])
      state.showAddTagsDialog.value = false
    } finally { stop() }
  })

  await test('deleting videos in the library view also removes their same-name covers', async () => {
    const { store, tab } = setup()
    fileApi.search = async () => ({
      files: [
        { id: 1, name: 'a.mp4', type: 'video', tag_ids: [] },
        { id: 2, name: 'a.jpg', type: 'image', tag_ids: [] },
        { id: 3, name: 'b.mp3', type: 'audio', tag_ids: [] },
        { id: 4, name: 'c.mkv', type: 'video', tag_ids: [] },
      ],
      total: 4, has_more: false,
    })
    await store.search()
    const previous = fileApi.delete
    const calls = []
    fileApi.delete = async (id, options) => {
      calls.push([id, options?.withCover === true])
      if (id === 1) return { success: true, removed_cover_ids: [2], removed_covers: ['A/a.jpg'], cover_failures: [] }
      if (id === 4) return { success: true, removed_cover_ids: [], removed_covers: [], cover_failures: ['A/c.jpg'] }
      return { success: true }
    }
    const { state, stop } = await setupActions('/src/components/BatchOperations.vue')
    try {
      // 媒体库视角打开：目标里有视频时说明封面一并删除
      state.confirmDelete(store.activeTab.files.slice())
      assert.equal(state.deletesCovers.value, true)
      // 打开之后切走视角不影响这次删除
      tab.browseMode = 'all'
      await state.deleteSelectedFiles()
      // 只给视频带 withCover；a.jpg 已作为 a.mp4 的封面删掉，不再单独请求
      assert.deepEqual(calls, [[1, true], [3, false], [4, true]])
      assert.deepEqual(store.activeTab.files.map(file => file.id), [])
      assert.equal(state.showDeleteDialog.value, false)
      assert.deepEqual(messages, [['success', '已移入回收站 4 项'], ['warning', '1 张封面图未能移入回收站']])

      // 工作区视角：不连带删封面，也不提示
      calls.length = 0; messages.length = 0
      store.activeTab.files = [{ id: 5, name: 'd.mp4', type: 'video', tag_ids: [] }]
      state.confirmDelete(store.activeTab.files.slice())
      assert.equal(state.deletesCovers.value, false)
      await state.deleteSelectedFiles()
      assert.deepEqual(calls, [[5, false]])

      // 媒体库视角但目标里没有视频：不显示封面说明
      tab.browseMode = 'library'
      state.confirmDelete([{ id: 6, name: 'e.mp3', type: 'audio', tag_ids: [] }])
      assert.equal(state.deletesCovers.value, false)
    } finally { stop(); fileApi.delete = previous }
  })

  await test('context bar does not count library tags left in a workspace tab condition', async () => {
    const { tags, tab } = setup()
    tab.browseMode = 'all'; tab.library = defaultLibraryView()
    tags.tags = TAGS.map(tag => ({ ...tag }))
    tab.searchQuery = { tags: [31, 40] }
    const { state, stop } = await setupActions('/src/components/BrowserContextBar.vue')
    try {
      assert.deepEqual(state.filters.value, [{ label: '标签', value: '收藏' }])
      assert.equal(state.filterCount.value, 1)
      // 只剩取值：没有筛选，「筛选」入口不出现
      tab.searchQuery = { tags: [31, 11] }
      assert.deepEqual(state.filters.value, [])
      assert.equal(state.filterCount.value, 0)
    } finally { stop() }
    const { default: component } = await server.ssrLoadModule('/src/components/BrowserContextBar.vue')
    const ssrApp = createSSRApp(component).use(getActivePinia()).use(ElementPlus)
    ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
    ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
    ssrApp.config.warnHandler = () => {}
    assert.doesNotMatch(await renderToString(ssrApp), /filter-entry|筛选 ·/)
  })

  await test('file cards and list rows show no library tags in the workspace view', async () => {
    const { tags, tab } = setup()
    tags.tags = TAGS.map(tag => ({ ...tag, color: tag.id === 40 ? '#40aa40' : '#31aa31' }))
    const { apiClient } = await server.ssrLoadModule('/src/api/client.ts')
    const previousPost = apiClient.post
    apiClient.post = async () => ({})
    const file = { id: 5, name: 'a.mp4', path: 'A/a.mp4', size: 1, type: 'video', modified_at: 1, tag_ids: [31, 40, 11] }
    const render = async (path, props) => {
      const { default: component } = await server.ssrLoadModule(path)
      const ssrApp = createSSRApp(component, props).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      return renderToString(ssrApp)
    }
    try {
      tab.browseMode = 'all'
      let card = await render('/src/components/FileCard.vue', { file, selected: false })
      assert.match(card, /1 个标签/)
      assert.equal((card.match(/class="tag-dot"/g) ?? []).length, 1)
      assert.doesNotMatch(card, /#31aa31/)
      let row = await render('/src/components/FileListItem.vue', { file, selected: false })
      assert.match(row, /收藏/)
      assert.doesNotMatch(row, /剧情|张艺谋/)
      // 全局视图同样不显示
      tab.isGlobalView = true
      card = await render('/src/components/FileCard.vue', { file, selected: false })
      assert.match(card, /1 个标签/)
      // 媒体库视角的列表照常显示全部标签
      tab.isGlobalView = false; tab.browseMode = 'library'
      row = await render('/src/components/FileListItem.vue', { file, selected: false })
      assert.match(row, /剧情/); assert.match(row, /张艺谋/); assert.match(row, /收藏/)
      card = await render('/src/components/FileCard.vue', { file, selected: false })
      assert.match(card, /3 个标签/)
      await new Promise(resolve => setTimeout(resolve, 200))
    } finally { apiClient.post = previousPost }
  })

  await test('workspace tag panel lists no facets and setting a facet makes a category that leaves the workspace filter', async () => {
    const { store, tags, tab, queries } = setup()
    tab.browseMode = 'all'; tab.library = defaultLibraryView()
    const PLAIN = { id: 60, name: '待看', parent_id: null, file_count: 0, created_at: '', color: '#6366f1' }
    const PLAIN_CHILD = { id: 61, name: '周末', parent_id: 60, file_count: 0, created_at: '', color: '#6366f1' }
    let tree = [...TAGS, WATCHED, PLAIN, PLAIN_CHILD]
    tagApi.getAll = async () => tree.map(tag => ({ ...tag }))
    const previous = { update: tagApi.update, list: libraryApi.list }
    const updates = []
    tagApi.update = async (id, body) => {
      updates.push([id, body])
      // 后端把它连同子标签改成全局标签；这里只模拟维度身份
      tree = tree.map(tag => (tag.id === id ? { ...tag, ...body } : tag))
      return { ...tags.tagMap.get(id), ...body }
    }
    libraryApi.list = async () => [LIBRARY]
    tab.searchQuery = { tags: [40, 41, 60] }
    await tags.loadTags('A')
    const { state, stop } = await loadPanel()
    try {
      assert.deepEqual(ids(state.displayTagList.value), [40, 41, 60, 61])
      assert.deepEqual([...tags.selectedTagIds].sort(byId), [40, 41, 60])
      await store.search()
      assert.deepEqual(queries.at(-1).tags, [40, 41, 60])

      // 右键「收藏」→「设为浏览维度」：建成分类维度；它和子标签从工作区的过滤里去掉，按剩下的「待看」重查
      state.selectedTag.value = tags.tagMap.get(40)
      await state.setFacetKind('category')
      await flush(); await flush()
      assert.deepEqual(updates, [[40, { facet_kind: 'category' }]])
      assert.equal(tags.tagMap.get(40).facet_kind, 'category')
      assert.deepEqual([...tags.selectedTagIds], [60])
      assert.deepEqual([...tab.searchQuery.tags], [60])
      assert.deepEqual(queries.at(-1).tags, [60])
      assert.deepEqual(messages.at(-1), ['success', '「收藏」已设为浏览维度，可以在媒体库设置里选用；它和下面的标签不再在工作区里显示'])
      // 面板里不再列它和它的子标签
      assert.deepEqual(ids(state.displayTagList.value), [60, 61])

      // 选着的只有要设为维度的那棵：清空选择，按当前视图重载，不再按看不见的标签过滤
      const count = queries.length
      state.selectedTag.value = tags.tagMap.get(60)
      await state.setFacetKind('category')
      await flush(); await flush()
      assert.deepEqual(updates.at(-1), [60, { facet_kind: 'category' }])
      assert.equal(tags.selectedTagIds.size, 0)
      assert.deepEqual(tab.searchQuery.tags ?? [], [])
      assert.ok(queries.length > count)
      assert.deepEqual(queries.at(-1).tags ?? [], [])
      assert.deepEqual(ids(state.displayTagList.value), [])
      assert.equal(state.emptyHint.value, '还没有标签')
    } finally {
      stop()
      tagApi.update = previous.update
      libraryApi.list = previous.list
      tagApi.getAll = async () => []
    }
  })

  await test('tag context menu offers one "set as browse facet" entry instead of person / category', async () => {
    const tags = useTagStore()
    tags.tags = [...TAGS, WATCHED].map(tag => ({ ...tag }))
    const { default: component } = await server.ssrLoadModule('/src/views/TagPanel.vue')
    // 渲染右键菜单：在组件 created 时选中一行并打开菜单
    const menuOf = async tagId => {
      const ssrApp = createSSRApp(component).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      ssrApp.mixin({
        created() {
          if (this.$.type.__name !== 'TagPanel') return
          this.$.setupState.selectedTag = tags.tagMap.get(tagId)
          this.$.setupState.contextMenuVisible = true
        },
      })
      const context = {}
      globalThis.document = { createElement: () => ({ style: {} }), body: { appendChild() {} } }
      let markup
      try { markup = await renderToString(ssrApp, context) } finally { delete globalThis.document }
      markup += Object.values(context.teleports ?? {}).join('')
      const menu = markup.slice(markup.indexOf('<div class="context-menu"'))
      return [...menu.matchAll(/class="context-menu-item[^"]*"[^>]*>[\s\S]*?<span[^>]*>([^<]*)<\/span>/g)].map(match => match[1].trim())
    }
    assert.deepEqual(await menuOf(40), ['创建子标签', '编辑标签', '设为浏览维度', '删除标签'])
    // 已有的人物维度：只有「取消浏览维度」，不再有「改为分类维度」
    assert.deepEqual(await menuOf(10), ['新建取值', '编辑标签', '取消浏览维度', '删除标签'])
    assert.deepEqual(await menuOf(30), ['新建取值', '编辑标签', '取消浏览维度', '删除标签'])
    // 子标签没有维度相关的项
    assert.deepEqual(await menuOf(41), ['创建子标签', '编辑标签', '删除标签'])
    for (const id of [40, 10, 31]) assert.equal((await menuOf(id)).some(text => /人物|分类/.test(text)), false)
  })

  // ── 维度图标：标签树、折叠捷径区、编辑弹窗里所有维度一个样 ──

  // 维度自带的图标五花八门：历史上人物维度默认 👤、分类维度默认 🗂️，也有没有图标或用户自选的
  const iconTag = (id, name, parentId, extra = {}) => ({ id, name, parent_id: parentId, file_count: 0, created_at: '', color: '#6366f1', ...extra })
  const ICON_TAGS = [
    iconTag(10, '导演', null, { facet_kind: 'person', icon: '👤' }),
    iconTag(11, '张艺谋', 10),
    iconTag(20, '演员', null, { facet_kind: 'person', icon: null }),
    iconTag(21, '巩俐', 20),
    iconTag(30, '类型', null, { facet_kind: 'category', icon: '🗂️' }),
    iconTag(31, '剧情', 30, { icon: '🎬' }),
    iconTag(33, '喜剧', 30),
    // 还没有取值的维度，颜色很浅
    iconTag(60, '出品方', null, { facet_kind: 'category', icon: '⭐', color: '#A5D6A7' }),
    iconTag(40, '收藏', null, { icon: '❤️' }),
    iconTag(45, '待看', null),
  ]
  const FACET_EMOJI = /👤|🗂️|⭐/

  /**
   * 用 SSR 渲染标签面板，created 时可以改面板自己的状态（例如打开编辑弹窗）。
   * el-dialog 在 SSR 里不渲染内容（要等挂载），换成打开时原样吐出插槽的桩。
   */
  const renderTagPanel = async (prepare = () => {}) => {
    const { default: component } = await server.ssrLoadModule('/src/views/TagPanel.vue')
    const ssrApp = createSSRApp(component).use(getActivePinia()).use(ElementPlus)
    ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
    ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
    ssrApp.config.warnHandler = () => {}
    // 覆盖 Element Plus 已注册的 ElDialog，Vue 会提示重复注册，这里不让它刷屏
    const previousWarn = console.warn
    console.warn = () => {}
    try {
      ssrApp.component('ElDialog', {
        props: { modelValue: Boolean },
        setup: (props, { slots }) => () => (props.modelValue
          ? h('div', { class: 'dialog-stub' }, [slots.default?.(), slots.footer?.()])
          : null),
      })
    } finally { console.warn = previousWarn }
    ssrApp.mixin({
      created() {
        if (this.$.type.__name === 'TagPanel') prepare(this.$.setupState)
      },
    })
    const context = {}
    globalThis.document = { createElement: () => ({ style: {} }), body: { appendChild() {} } }
    let markup
    try { markup = await renderToString(ssrApp, context) } finally { delete globalThis.document }
    return (markup + Object.values(context.teleports ?? {}).join('')).replace(/<!--[\s\S]*?-->/g, '')
  }
  /** 把标签树切成行：标签 id → 这一行（.tag-item）里面的内容 */
  const tagRows = markup => {
    const list = markup.slice(markup.indexOf('class="tag-list'))
    return new Map([...list.matchAll(/data-tag-id="(\d+)"[^>]*>([\s\S]*?)<\/div>/g)].map(match => [Number(match[1]), match[2]]))
  }

  await test('library tag tree draws one shared facet icon whatever the tag icon or kind', async () => {
    const { tab, tags, library } = setup()
    tags.tags = ICON_TAGS.map(tag => ({ ...tag }))
    library.libraries = [{ ...LIBRARY, facet_ids: [30, 10, 20, 60] }]
    tags.toggleExpand(30)
    let rows = tagRows(await renderTagPanel())
    assert.deepEqual([...rows.keys()].sort((a, b) => a - b), [10, 20, 30, 31, 33, 60])
    for (const id of [10, 20, 30, 60]) {
      const row = rows.get(id)
      // 每个维度恰好一个统一图标，不画自己的 emoji，也不画色点
      assert.equal(row.match(/class="facet-icon/g)?.length, 1, `维度 ${id}`)
      assert.match(row, /tag-facet-icon/)
      assert.doesNotMatch(row, /class="tag-icon"|class="tag-dot"/)
      assert.doesNotMatch(row, FACET_EMOJI)
      // 维度颜色传给图标着色
      assert.match(row, new RegExp(`--facet-color:${ICON_TAGS.find(tag => tag.id === id).color}`, 'i'))
    }
    // 人物维度与分类维度画的是同一个图形
    const glyph = row => row.slice(row.indexOf('class="facet-icon'), row.indexOf('class="tag-name"')).replace(/style="[^"]*"/g, '')
    assert.equal(glyph(rows.get(10)), glyph(rows.get(30)))
    // 有取值的维度画展开箭头；还没有取值的维度在箭头的位置留空，名称与其他维度对齐
    assert.match(rows.get(30), /tag-expand-btn/)
    assert.match(rows.get(60), /tag-child-indent/)
    assert.doesNotMatch(rows.get(60), /tag-expand-btn/)
    // 取值照旧显示自己的图标或色点
    assert.match(rows.get(31), /class="tag-icon"[^>]*>🎬</)
    assert.doesNotMatch(rows.get(31), /facet-icon/)
    assert.match(rows.get(33), /class="tag-dot"/)

    // 管理模式：维度同样保留箭头列与统一图标
    rows = tagRows(await renderTagPanel(state => { state.isManageMode = true }))
    assert.match(rows.get(60), /tag-child-indent/)
    for (const id of [10, 20, 30, 60]) assert.match(rows.get(id), /class="facet-icon/)

    // 工作区视角没有维度：普通标签照旧按自己的图标或色点显示
    tab.browseMode = 'all'
    const markup = await renderTagPanel()
    rows = tagRows(markup)
    assert.deepEqual([...rows.keys()].sort((a, b) => a - b), [40, 45])
    assert.match(rows.get(40), /class="tag-icon"[^>]*>❤️</)
    assert.match(rows.get(45), /class="tag-dot"/)
    assert.doesNotMatch(markup, /facet-icon/)
  })

  await test('editing a facet shows the shared facet icon instead of the emoji picker', async () => {
    const { tab, tags, library } = setup()
    tags.tags = ICON_TAGS.map(tag => ({ ...tag }))
    library.libraries = [{ ...LIBRARY, facet_ids: [30, 10, 20, 60] }]
    const dialogOf = async tagId => {
      const markup = await renderTagPanel(state => {
        const tag = tags.tagMap.get(tagId)
        state.editingTag = { ...tag, icon: tag.icon || '' }
        state.showEditDialog = true
      })
      return markup.slice(markup.indexOf('class="dialog-stub"'))
    }
    for (const id of [10, 30]) {
      const dialog = await dialogOf(id)
      assert.match(dialog, /dialog-icon-btn facet-locked/)
      assert.match(dialog, /class="facet-icon/)
      assert.doesNotMatch(dialog, /点击选择图标|移除图标/)
      assert.doesNotMatch(dialog, FACET_EMOJI)
    }
    // 普通标签与取值照旧可以选图标、移除图标
    tab.browseMode = 'all'
    let dialog = await dialogOf(40)
    assert.match(dialog, /点击选择图标/)
    assert.match(dialog, /移除图标/)
    assert.match(dialog, /❤️/)
    assert.doesNotMatch(dialog, /facet-locked|facet-icon/)
    tab.browseMode = 'library'
    dialog = await dialogOf(31)
    assert.match(dialog, /点击选择图标/)
    assert.doesNotMatch(dialog, /facet-locked/)
  })

  await test('library tag tree only manages tags: clicks expand facets and never move the file area', async () => {
    const { store, tab, tags, library, queries } = setup({ facetId: 10, valueId: 11 })
    // 本库多一个还没有取值的维度「出品方」
    const MAKER = { id: 60, name: '出品方', parent_id: null, facet_kind: 'category', file_count: 0, created_at: '', color: '#6366f1' }
    serveLibraryTree(MAKER)
    library.libraries = [{ ...LIBRARY, facet_ids: [30, 10, 20, 60] }]
    const restoreCounts = stubLibraryCounts()
    await tags.loadTags(undefined)
    const { state, stop } = await loadPanel()
    const node = id => state.displayTagList.value.find(item => item.tag.id === id)
    const click = (id, multi = false) => state.handleTagClick(node(id), { ctrlKey: multi, metaKey: false })
    const previousApply = store.applyLibraryTag, previousCreate = tagApi.create
    let moved = 0
    store.applyLibraryTag = async () => { moved++ }
    try {
      await store.search()
      const before = plain(tab.library), count = queries.length
      assert.deepEqual(ids(state.displayTagList.value), [10, 20, 30, 60])
      // 点有取值的维度：等同点展开箭头，并记住折叠状态
      click(30)
      assert.equal(tags.expandedTagIds.has(30), true)
      assert.deepEqual(JSON.parse(storage.get(EXPANDED_FACETS_KEY)), [30])
      assert.deepEqual(ids(state.displayTagList.value), [10, 20, 30, 31, 32, 60])
      // 点取值、更深的历史标签、Ctrl 多选：什么都不变
      click(31); click(32); click(31, true)
      assert.equal(tags.expandedTagIds.has(31), true)
      assert.equal(tags.selectedTagIds.size, 0)
      click(30)
      assert.equal(tags.expandedTagIds.has(30), false)
      assert.deepEqual(JSON.parse(storage.get(EXPANDED_FACETS_KEY)), [])
      // 还没有取值的维度：没有可展开的，不改记住的折叠状态
      click(60)
      assert.equal(tags.expandedTagIds.has(60), false)
      // 文件浏览区不动：位置、条件、查询都没变，也没走「去这个维度 / 取值」
      await flush()
      assert.deepEqual(plain(tab.library), before)
      assert.equal(queries.length, count)
      assert.equal(moved, 0)

      // 悬停提示写明能做什么
      assert.equal(state.rowHint(node(30)), '点击展开或收起；右键可新建取值。按取值筛选文件请用文件区里的交叉筛选条')
      assert.equal(state.rowHint(node(60)), '右键可新建取值')
      tags.toggleExpand(10)
      assert.equal(state.rowHint(node(11)), '可拖到媒体卡片上加给文件；右键编辑或删除')
      // 检索时维度被强制展开，点了不变，提示也不写「点击展开」
      state.searchQuery.value = '张'
      assert.equal(state.rowHint(node(10)), '右键可新建取值')
      click(10)
      assert.equal(tags.expandedTagIds.has(10), true)
      state.searchQuery.value = ''
      // 管理模式不提示
      state.toggleManageMode()
      assert.equal(state.rowHint(node(30)), undefined)
      state.toggleManageMode()

      // 右键维度「新建取值」：父标签就是这个维度，建成后展开它
      tagApi.create = async body => ({ id: 97, file_count: 0, created_at: '', ...body })
      state.selectedTag.value = tags.tagMap.get(60)
      state.createChildTag()
      assert.equal(state.showCreateDialog.value, true)
      assert.equal(state.newTag.value.parentId, 60)
      state.newTag.value.name = '某公司'
      await state.createTag()
      assert.equal(tags.tagMap.get(97).parent_id, 60)
      assert.equal(tags.expandedTagIds.has(60), true)
      assert.ok(ids(state.displayTagList.value).includes(97))
      await flush()
      assert.deepEqual(plain(tab.library), before)
    } finally {
      store.applyLibraryTag = previousApply
      tagApi.create = previousCreate
      stop()
      restoreCounts()
      tagApi.getAll = async () => []
    }
  })

  await test('UI-09: a docked detail panel stays open without a selection and announces only real opens and closes; the drawer still follows the selection', async () => {
    const store = useFileStore(), app = useAppStore()
    store.activeTab.files = [1, 2].map(id => ({ id, name: `${id}.mp4`, path: `A/${id}.mp4`, size: 1, modified_at: 1, type: 'video', tag_ids: [] }))
    store.clearSelection()
    app.detailPanelVisible = true
    const { onBeforeLayoutShift } = await server.ssrLoadModule('/src/utils/layoutFlip.ts')
    // 记下通知时的时长与当时的选择状态
    const shifts = []
    const off = onBeforeLayoutShift(duration => shifts.push([duration, store.hasSelection]))
    globalThis.window = { innerWidth: 1400 }
    const { state, stop } = await setupActions('/src/views/MainLayout.vue')
    try {
      // 停靠形态：没选中也显示；选中、换选、清空都不改布局，不通知
      assert.equal(state.detailShown.value, true)
      store.selectFile(1); await nextTick()
      assert.equal(state.detailShown.value, true)
      store.selectFile(2); await nextTick()
      store.clearSelection(); await nextTick()
      assert.equal(state.detailShown.value, true)
      assert.deepEqual(shifts, [])
      // 详情显隐按钮：退场 220ms、进场 320ms，各通知一次
      app.toggleDetailPanel(); await nextTick()
      assert.equal(state.detailShown.value, false)
      assert.deepEqual(shifts, [[220, false]])
      app.toggleDetailPanel(); await nextTick()
      assert.equal(state.detailShown.value, true)
      assert.deepEqual(shifts, [[220, false], [320, false]])
      // 抽屉形态（窗口 1000px）：只在有活动项时出现，开合都不通知
      globalThis.window.innerWidth = 1000; state.syncViewport(); await nextTick()
      assert.equal(state.detailShown.value, false)
      store.selectFile(2); await nextTick()
      assert.equal(state.detailShown.value, true)
      store.clearSelection(); await nextTick()
      assert.equal(state.detailShown.value, false)
      // 抽屉形态下关掉详情：有选择也不出现
      app.toggleDetailPanel(); store.selectFile(1); await nextTick()
      assert.equal(state.detailShown.value, false)
      app.toggleDetailPanel(); store.clearSelection(); await nextTick()
      assert.equal(shifts.length, 2)
      // 窗口变宽回到停靠：详情栏进场，通知一次
      globalThis.window.innerWidth = 1400; state.syncViewport(); await nextTick()
      assert.equal(state.detailShown.value, true)
      assert.deepEqual(shifts.at(-1), [320, false]); assert.equal(shifts.length, 3)
      // 有 matchMedia 时以它为准（与样式里的断点同一套判定）
      globalThis.window.matchMedia = () => ({ matches: false }); state.syncViewport(); await nextTick()
      assert.equal(state.detailShown.value, false); assert.equal(shifts.length, 3)
      globalThis.window.matchMedia = query => ({ matches: query === '(min-width: 1280px)' }); state.syncViewport(); await nextTick()
      assert.equal(state.detailShown.value, true); assert.equal(shifts.length, 4)
      // 移动宽度：有选择也不显示
      delete globalThis.window.matchMedia
      globalThis.window.innerWidth = 700; state.syncViewport(); await nextTick()
      store.selectFile(1); await nextTick()
      assert.equal(state.detailShown.value, false); assert.equal(shifts.length, 4)
    } finally {
      off(); stop()
      store.clearSelection()
      delete globalThis.window
    }
  })

  await test('collapsed sidebar: a facet click in a library opens the sidebar at it, the workspace rail has no facets', async () => {
    const { store, app, tab, tags, queries } = setup({ facetId: 10, valueId: 11 })
    serveLibraryTree()
    const restoreCounts = stubLibraryCounts()
    await tags.loadTags(undefined)
    await store.search()
    const { default: component } = await server.ssrLoadModule('/src/views/MainLayout.vue')
    const ssrApp = createSSRApp({}); ssrApp.provide(ssrContextKey, { modules: new Set() })
    const scope = effectScope(), previousWarn = console.warn
    const scrolled = []
    globalThis.document = {
      createElement: () => ({ style: {} }), body: { appendChild() {} },
      querySelector: selector => { scrolled.push(selector); return null },
    }
    let state
    try {
      console.warn = () => {}
      state = ssrApp.runWithContext(() => scope.run(() => component.setup({}, { expose() {}, emit() {} })))
      const node = id => state.collapsedTagFlatList.value.find(item => item.tag.id === id)
      const before = plain(tab.library), count = queries.length
      // 媒体库视角：窄列只列本库的维度，不列取值
      assert.deepEqual(ids(state.collapsedTagFlatList.value), [10, 20, 30])
      assert.equal(state.collapsedTagTitle(node(10)), '导演（里面已选 1 个）：点击展开侧栏查看取值')
      assert.equal(state.collapsedTagTitle(node(30)), '类型：点击展开侧栏查看取值')

      // 侧栏折叠时点维度：展开侧栏并在标签树里展开这个维度，文件区不动
      app.sidebarCollapsed = true
      state.handleCollapsedTagClick(30)
      await nextTick()
      assert.equal(app.sidebarCollapsed, false)
      assert.equal(tags.expandedTagIds.has(30), true)
      assert.equal(scrolled.length, 1)
      assert.deepEqual(plain(tab.library), before)
      await flush()
      assert.equal(queries.length, count)

      // 窄窗口：侧栏展不开，什么都不做，提示也不写「点击展开侧栏」
      app.sidebarCollapsed = true
      state.isMobile.value = true
      state.handleCollapsedTagClick(10)
      await nextTick()
      assert.equal(app.sidebarCollapsed, true)
      assert.equal(tags.expandedTagIds.has(10), false)
      assert.equal(state.collapsedTagTitle(node(30)), '类型')
      state.isMobile.value = false

      // 工作区视角：窄列里没有维度
      tab.browseMode = 'all'
      assert.deepEqual(ids(state.collapsedTagFlatList.value), [40, 41])
      assert.equal(state.collapsedHiddenLit(node(40)), 0)
      assert.equal(state.collapsedTagTitle(node(40)), '收藏')
    } finally {
      scope.stop()
      console.warn = previousWarn
      delete globalThis.document
      restoreCounts()
      tagApi.getAll = async () => []
    }
  })

  await test('collapsed sidebar draws the same facet icon as the tag tree for every facet', async () => {
    const { tab, tags, library } = setup()
    tags.tags = ICON_TAGS.map(tag => ({ ...tag }))
    library.libraries = [{ ...LIBRARY, facet_ids: [30, 10, 20, 60] }]
    const { apiClient } = await server.ssrLoadModule('/src/api/client.ts')
    const { default: component } = await server.ssrLoadModule('/src/views/MainLayout.vue')
    // 渲染整个主布局，只取侧栏折叠后的窄列，按图标格切开
    const railItems = async () => {
      const ssrApp = createSSRApp(component).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      // 底栏的后台任务一渲染就去读时长覆盖率：给个空回应
      const previousGet = apiClient.get
      apiClient.get = async () => ({})
      globalThis.document = { createElement: () => ({ style: {} }), body: { appendChild() {} }, querySelector: () => null }
      let markup
      try { markup = await renderToString(ssrApp, {}) } finally { delete globalThis.document; apiClient.get = previousGet }
      markup = markup.replace(/<!--[\s\S]*?-->/g, '')
      const rail = markup.slice(markup.indexOf('class="sidebar-collapsed-tags"'), markup.indexOf('</aside>'))
      return rail.split('class="collapsed-tag-item').slice(1)
    }
    // 媒体库视角：每个维度一个统一图标，人物、分类、没有图标、自选图标都一样，颜色跟维度走
    let items = await railItems()
    assert.equal(items.length, 4)
    for (const item of items) {
      assert.equal(item.match(/class="facet-icon/g)?.length, 1)
      assert.doesNotMatch(item, /collapsed-tag-emoji|collapsed-tag-dot/)
      assert.doesNotMatch(item, FACET_EMOJI)
    }
    assert.match(items.join(''), /--facet-color:#A5D6A7/i)
    // 工作区视角：普通标签照旧是自己的图标或色点
    tab.browseMode = 'all'
    items = await railItems()
    assert.equal(items.length, 2)
    assert.match(items[0] + items[1], /class="collapsed-tag-emoji"[^>]*>❤️</)
    assert.match(items[0] + items[1], /class="collapsed-tag-dot"/)
    assert.doesNotMatch(items.join(''), /facet-icon/)
  })

  // ── 交叉筛选条：一行只被别的维度（与普通标签）上的已选条件收窄，数字与相对先后仍按整库计数 ──

  const chipTag = (id, name, parentId, extra = {}) => ({ id, name, parent_id: parentId, file_count: 0, created_at: '', ...extra })
  const CROSS_TAGS = [
    chipTag(30, '类型', null, { facet_kind: 'category', color: '#300' }),
    chipTag(31, '剧情', 30), chipTag(33, '喜剧', 30), chipTag(34, '动作', 30),
    chipTag(32, '文艺片', 31),
    chipTag(10, '导演', null, { facet_kind: 'person', color: '#100' }),
    chipTag(11, '张艺谋', 10), chipTag(12, '冯小刚', 10),
    chipTag(20, '演员', null, { facet_kind: 'person' }),
    chipTag(40, '收藏', null),
  ]
  const crossInput = (view, overview) => {
    const tagMap = new Map(CROSS_TAGS.map(tag => [tag.id, tag]))
    const facets = [30, 10, 20].map(id => tagMap.get(id))
    const places = new Map([[31, 30], [32, 30], [33, 30], [34, 30], [11, 10], [12, 10]].map(([id, facetId]) => [id, { facetId }]))
    return {
      facets,
      valuesOf: facetId => CROSS_TAGS.filter(tag => tag.parent_id === facetId),
      tagMap,
      places,
      view: { facetId: null, valueId: null, conds: [], ...view },
      overview,
    }
  }
  const OVERVIEW = { facets: { 30: { 33: 5, 31: 3 }, 10: { 11: 2, 12: 2 } } }
  const chipRows = rows => rows.map(row => [row.key, row.label, row.chips.map(chip => chip.tag.id)])

  await test('cross filter sorts values by library totals, then by name, then by id, leaving the input alone', async () => {
    const tag = (id, name) => chipTag(id, name, 1)
    const values = [tag(1, '张三'), tag(2, '李四'), tag(3, '王五'), tag(4, '第10集'), tag(5, '第2集'), tag(6, '李四')]
    const before = values.map(item => item.id)
    // 中文按拼音，数字按大小，同名按 id
    assert.deepEqual(sortFacetValues(values).map(item => item.id), [5, 4, 2, 6, 3, 1])
    assert.deepEqual(sortFacetValues(values, null).map(item => item.id), [5, 4, 2, 6, 3, 1])
    assert.deepEqual(sortFacetValues(values, { 3: 5, 1: 2, 6: 2 }).map(item => item.id), [3, 6, 1, 5, 4, 2])
    assert.deepEqual(values.map(item => item.id), before)
  })

  await test('cross filter rows list every value until a pick in another facet narrows them', async () => {
    // 没有条件：每个维度列出全部直接取值（含库里还没有的，总数为 0），按维度条顺序；
    // 没有取值的维度（演员）照样出一行，右侧空着，不写占位说明
    const rows = buildCrossFilterRows(crossInput({}, OVERVIEW))
    assert.deepEqual(chipRows(rows), [['facet:30', '类型', [33, 31, 34]], ['facet:10', '导演', [12, 11]], ['facet:20', '演员', []]])
    assert.equal('emptyText' in rows[2], false)
    assert.deepEqual(rows[0].chips.map(chip => chip.total), [5, 3, 0])
    assert.equal(rows[0].color, '#300')
    assert.equal(rows.flatMap(row => row.chips).every(chip => !chip.on && chip.isValue), true)
    // 点选了芯片、收窄结果还没到：先全列，芯片的有无、先后与总数都不变，只是选中态
    for (const conds of [[34], [34, 12], [11, 33, 34]]) {
      const next = buildCrossFilterRows(crossInput({ conds }, OVERVIEW))
      assert.deepEqual(chipRows(next), chipRows(rows), String(conds))
      assert.deepEqual(next.flatMap(row => row.chips.map(chip => chip.total)), rows.flatMap(row => row.chips.map(chip => chip.total)))
      assert.deepEqual(next.flatMap(row => row.chips.filter(chip => chip.on).map(chip => chip.tag.id)).sort(byId), [...conds].sort(byId))
    }
    // 整库计数还没取到：数字都不显示，取值按名字排
    const unnumbered = buildCrossFilterRows(crossInput({}, null))
    assert.deepEqual(chipRows(unnumbered), [['facet:30', '类型', [34, 31, 33]], ['facet:10', '导演', [12, 11]], ['facet:20', '演员', []]])
    assert.equal(unnumbered.flatMap(row => row.chips).every(chip => chip.total === null), true)
    assert.deepEqual(chipRows(buildCrossFilterRows(crossInput({}, { facets: {} }))).map(row => row[2]), [[34, 31, 33], [12, 11], []])
    assert.deepEqual(buildCrossFilterRows(crossInput({}, { facets: {} }))[0].chips.map(chip => chip.total), [0, 0, 0])

    // 收窄结果到了。选了「喜剧」：类型一行是它自己的条件，照旧全列；导演一行只剩与喜剧共同标记过条目的「张艺谋」；
    // 演员本来就没有取值，这一行右侧空着
    const narrowed = (view, facets) => buildCrossFilterRows({ ...crossInput(view, OVERVIEW), matches: { facets } })
    const totals = list => list.map(row => row.chips.map(chip => chip.total))
    let next = narrowed({ conds: [33] }, { 10: { 11: 2 }, 20: {} })
    assert.deepEqual(chipRows(next), [['facet:30', '类型', [33, 31, 34]], ['facet:10', '导演', [11]], ['facet:20', '演员', []]])
    // 数字仍是整库计数，不是交集里的条目数
    assert.deepEqual(totals(next), [[5, 3, 0], [2], []])
    // 两个维度都有已选：各行被对方收窄，自己已选的不论命中与否都留在原位；剩下的相对先后与数字不变
    next = narrowed({ conds: [33, 12] }, { 30: { 31: 1 }, 10: { 11: 2 } })
    assert.deepEqual(chipRows(next).slice(0, 2), [['facet:30', '类型', [33, 31]], ['facet:10', '导演', [12, 11]]])
    assert.deepEqual(totals(next).slice(0, 2), [[5, 3], [2, 2]])
    assert.deepEqual(next.flatMap(row => row.chips.filter(chip => chip.on).map(chip => chip.tag.id)).sort(byId), [12, 33])
    // 条件的先后不影响结果
    assert.deepEqual(chipRows(narrowed({ conds: [12, 33] }, { 30: { 31: 1 }, 10: { 11: 2 } })), chipRows(next))
    // 收窄后一个不剩：这一行照样出，右侧空着，不写占位说明
    next = narrowed({ conds: [33] }, { 10: {} })
    assert.deepEqual(chipRows(next), [['facet:30', '类型', [33, 31, 34]], ['facet:10', '导演', []], ['facet:20', '演员', []]])
    // 结果里没有这个维度的键（还没统计到、或后端跳过了它）：这一行不收窄
    assert.deepEqual(chipRows(narrowed({ conds: [33] }, {})), chipRows(buildCrossFilterRows(crossInput({ conds: [33] }, OVERVIEW))))
    assert.deepEqual(chipRows(narrowed({ conds: [33] }, { 20: {} }))[1], ['facet:10', '导演', [12, 11]])
    // 没有任何条件：带着（别的条件留下的）结果也不收窄
    assert.deepEqual(chipRows(narrowed({}, { 30: {}, 10: {}, 20: {} })), chipRows(rows))
    // 只有本维度自己的条件：这一行不看结果，照旧全列（含 0 条目的取值）
    assert.deepEqual(chipRows(narrowed({ conds: [33] }, { 30: {}, 10: { 11: 2 } }))[0], ['facet:30', '类型', [33, 31, 34]])
    // 普通标签没有归属：收窄每一个维度行，「标签」一行照旧
    next = narrowed({ conds: [40] }, { 30: { 31: 1 }, 10: {}, 20: {} })
    assert.deepEqual(chipRows(next), [
      ['facet:30', '类型', [31]], ['facet:10', '导演', []], ['facet:20', '演员', []], ['plain', '标签', [40]],
    ])
    // 历史深层标签算所属维度自己的条件：不收窄本行（自己排在行末），收窄别的行
    next = narrowed({ conds: [32] }, { 30: {}, 10: { 12: 1 } })
    assert.deepEqual(chipRows(next).slice(0, 2), [['facet:30', '类型', [33, 31, 34, 32]], ['facet:10', '导演', [12]]])
    // 取值页：这一页的取值收窄每一行，「合作导演」也只列与它共同标记过条目的取值
    next = narrowed({ facetId: 10, valueId: 11, conds: [33] }, { 10: {}, 30: { 31: 1 } })
    assert.deepEqual(chipRows(next), [['facet:30', '类型', [33, 31]], ['facet:20', '演员', []], ['facet:10', '合作导演', []]])
    // 取值页上没有附加条件：所在维度那一行同样按这一页的取值收窄，没有合作过的不列
    next = narrowed({ facetId: 10, valueId: 11 }, { 30: { 33: 2 }, 10: {} })
    assert.deepEqual(chipRows(next), [['facet:30', '类型', [33]], ['facet:20', '演员', []], ['facet:10', '合作导演', []]])
    next = narrowed({ facetId: 10, valueId: 11 }, { 30: { 33: 2 }, 10: { 11: 2, 12: 1 } })
    assert.deepEqual(chipRows(next), [['facet:30', '类型', [33]], ['facet:20', '演员', []], ['facet:10', '合作导演', [12]]])
    // 已经选为附加条件的同维度取值始终保留，不论有没有共同条目
    next = narrowed({ facetId: 10, valueId: 11, conds: [12] }, { 30: {}, 10: {} })
    assert.deepEqual(chipRows(next).at(-1), ['facet:10', '合作导演', [12]])
    // 传入的数据不被改动
    assert.deepEqual(OVERVIEW, { facets: { 30: { 33: 5, 31: 3 }, 10: { 11: 2, 12: 2 } } })
  })

  await test('cross filter on a value page moves its own facet last and lists extra conditions', async () => {
    // 人物取值页：所在维度排最后，叫「合作导演」，不列这一页的取值
    let rows = buildCrossFilterRows(crossInput({ facetId: 10, valueId: 11 }, OVERVIEW))
    assert.deepEqual(chipRows(rows), [['facet:30', '类型', [33, 31, 34]], ['facet:20', '演员', []], ['facet:10', '合作导演', [12]]])
    // 分类取值页：叫「兼属类型」
    rows = buildCrossFilterRows(crossInput({ facetId: 30, valueId: 31 }, OVERVIEW))
    assert.deepEqual(chipRows(rows), [['facet:10', '导演', [12, 11]], ['facet:20', '演员', []], ['facet:30', '兼属类型', [33, 34]]])
    // 条件里的历史深层标签排在所属维度行末尾（只能去掉）；普通标签单独一行；重复的条件只出现一次
    rows = buildCrossFilterRows(crossInput({ conds: [32, 40, 32, 33, 40, 999] }, OVERVIEW))
    assert.deepEqual(chipRows(rows), [
      ['facet:30', '类型', [33, 31, 34, 32]], ['facet:10', '导演', [12, 11]], ['facet:20', '演员', []], ['plain', '标签', [40]],
    ])
    const deep = rows[0].chips.at(-1)
    assert.deepEqual({ on: deep.on, isValue: deep.isValue, total: deep.total }, { on: true, isValue: false, total: null })
    const plainRow = rows.find(row => row.key === 'plain')
    assert.deepEqual(plainRow.chips.map(chip => [chip.on, chip.isValue, chip.total]), [[true, false, null]])
    assert.equal(plainRow.facetId, null)
    // 没有取值的维度，条件里也没有它的标签：照样占一行，右侧空着
    const actor = rows.find(row => row.key === 'facet:20')
    assert.deepEqual([actor.facetId, actor.label, actor.chips], [20, '演员', []])
  })

  await test('cross filter keeps the own facet row on a value page even when it has no other value', async () => {
    // 导演只剩张艺谋一个取值：在张艺谋这一页，「合作导演」一行没有芯片，右侧空着，仍排在最后
    const input = crossInput({ facetId: 10, valueId: 11 }, OVERVIEW)
    input.valuesOf = id => CROSS_TAGS.filter(tag => tag.parent_id === id && tag.id !== 12)
    assert.deepEqual(chipRows(buildCrossFilterRows(input)), [['facet:30', '类型', [33, 31, 34]], ['facet:20', '演员', []], ['facet:10', '合作导演', []]])
    // 这一页的取值下有历史深层标签被选为条件：这一行列出它（排最后）
    const deepTag = chipTag(15, '早期作品', 11)
    input.tagMap = new Map([...input.tagMap, [15, deepTag]])
    input.places = new Map([...input.places, [15, { facetId: 10 }]])
    input.view = { ...input.view, conds: [15] }
    const withDeep = buildCrossFilterRows(input).at(-1)
    assert.deepEqual([withDeep.key, withDeep.label, withDeep.chips.map(chip => chip.tag.id)], ['facet:10', '合作导演', [15]])
  })

  await test('cross filter chip hints follow the library wording', async () => {
    const [genre] = buildCrossFilterRows(crossInput({ conds: [33, 32] }, OVERVIEW))
    const chip = id => genre.chips.find(item => item.tag.id === id)
    const poster = libraryWording('poster'), frame = libraryWording('frame')
    assert.equal(describeCrossFilterChip(chip(31), poster), '库里共有 3 部影片带“剧情”。点击只看同时带“剧情”的影片')
    assert.equal(describeCrossFilterChip(chip(34), poster), '库里还没有带“动作”的影片。点击只看同时带“动作”的影片')
    assert.equal(describeCrossFilterChip(chip(33), poster), '库里共有 5 部影片带“喜剧”。点击去掉“喜剧”这个条件')
    assert.equal(describeCrossFilterChip(chip(32), poster), '点击去掉“文艺片”这个条件')
    assert.equal(describeCrossFilterChip({ ...chip(31), total: null }, poster), '点击只看同时带“剧情”的影片')
    assert.equal(describeCrossFilterChip(chip(31), frame), '库里共有 3 个视频带“剧情”。点击只看同时带“剧情”的视频')
  })

  // 「类型」改为不可交叉的同一份数据
  const exclusiveInput = (view, overview) => {
    const input = crossInput(view, overview)
    const genre = { ...input.tagMap.get(30), facet_multi: false }
    input.tagMap = new Map([...input.tagMap, [30, genre]])
    input.facets = input.facets.map(facet => (facet.id === 30 ? genre : facet))
    return input
  }

  await test('cross filter scopes group facets by the picks made outside each of them', async () => {
    const scopes = input => buildCrossFilterScopes(input).map(scope => [scope.facetIds, scope.conds])
    const places = crossInput({}).places
    // 收窄一行的条件：取值页的取值，加上附加条件里不属于这个维度的，去重、按 id 升序
    assert.deepEqual(crossFilterNarrowing({ valueId: null, conds: [] }, places, 30), [])
    assert.deepEqual(crossFilterNarrowing({ valueId: 11, conds: [40, 33, 12, 33, 40] }, places, 30), [11, 12, 40])
    assert.deepEqual(crossFilterNarrowing({ valueId: 11, conds: [40, 33, 12] }, places, 10), [11, 33, 40])
    assert.deepEqual(crossFilterNarrowing({ valueId: null, conds: [32] }, places, 30), [])
    // 没有条件、停在取值墙上：没有哪一行要收窄
    assert.deepEqual(scopes(crossInput({})), [])
    assert.deepEqual(scopes(crossInput({ facetId: 30 })), [])
    // 只在「类型」里选了：类型自己不出 scope，其余维度条件相同，并成一组（按维度条顺序）
    assert.deepEqual(scopes(crossInput({ conds: [33] })), [[[10, 20], [33]]])
    // 两个维度都选了：各看对方的，第三个维度看两个；条件先后不同结果相同
    const both = [[[30], [12]], [[10], [33]], [[20], [12, 33]]]
    assert.deepEqual(scopes(crossInput({ conds: [12, 33] })), both)
    assert.deepEqual(scopes(crossInput({ conds: [33, 12] })), both)
    // 取值页：这一页的取值收窄每一行，包括它自己的维度
    assert.deepEqual(scopes(crossInput({ facetId: 10, valueId: 11, conds: [33] })), [[[30], [11]], [[10, 20], [11, 33]]])
    assert.deepEqual(scopes(crossInput({ facetId: 10, valueId: 11 })), [[[30, 10, 20], [11]]])
    // 普通标签收窄每个维度
    assert.deepEqual(scopes(crossInput({ conds: [40] })), [[[30, 10, 20], [40]]])
    // 历史深层标签算所属维度自己的条件
    assert.deepEqual(scopes(crossInput({ conds: [32] })), [[[10, 20], [32]]])
    // 不可交叉维度的取值页：那一行不列取值，不用统计
    assert.deepEqual(scopes(exclusiveInput({ facetId: 30, valueId: 31 })), [[[10, 20], [31]]])
    // 不可交叉维度在别的位置照常统计
    assert.deepEqual(scopes(exclusiveInput({ conds: [11] })), [[[30, 20], [11]]])
  })

  await test('cross filter marks single-value facets and keeps their row, empty, on their own value page', async () => {
    // 「全部」：不可交叉的维度那一行照常列出全部取值，只是标成单选
    let rows = buildCrossFilterRows(exclusiveInput({}, OVERVIEW))
    assert.deepEqual(chipRows(rows), [['facet:30', '类型', [33, 31, 34]], ['facet:10', '导演', [12, 11]], ['facet:20', '演员', []]])
    assert.deepEqual(rows.map(row => row.exclusive), [true, false, false])
    // 在「剧情」这一页：同一维度不可能兼属别的取值，这一行不列取值，但照样占一行（排最后），
    // 标题用维度名本身（谈不上「兼属」），右侧空着，不写占位说明
    rows = buildCrossFilterRows(exclusiveInput({ facetId: 30, valueId: 31 }, OVERVIEW))
    assert.deepEqual(chipRows(rows), [['facet:10', '导演', [12, 11]], ['facet:20', '演员', []], ['facet:30', '类型', []]])
    assert.equal(rows.at(-1).exclusive, true)
    // 库只有这一个不可交叉维度：取值页上筛选条也不会整条消失
    const single = exclusiveInput({ facetId: 30, valueId: 31 }, OVERVIEW)
    single.facets = single.facets.filter(facet => facet.id === 30)
    assert.deepEqual(chipRows(buildCrossFilterRows(single)), [['facet:30', '类型', []]])
    // 条件里有这一页取值下的历史深层标签、或切换为不可交叉前留下的同维度取值：照样列出，只能去掉
    rows = buildCrossFilterRows(exclusiveInput({ facetId: 30, valueId: 31, conds: [32, 33, 40] }, OVERVIEW))
    assert.deepEqual(chipRows(rows), [
      ['facet:10', '导演', [12, 11]], ['facet:20', '演员', []], ['facet:30', '类型', [32, 33]], ['plain', '标签', [40]],
    ])
    const own = rows.find(row => row.key === 'facet:30')
    assert.equal(own.exclusive, true)
    assert.deepEqual(own.chips.map(chip => [chip.on, chip.isValue, chip.total]), [[true, false, null], [true, false, null]])
    assert.equal(rows.find(row => row.key === 'plain').exclusive, false)
    // 可交叉维度的取值页不受影响：仍列出同维度的其他取值
    rows = buildCrossFilterRows(exclusiveInput({ facetId: 10, valueId: 11 }, OVERVIEW))
    assert.deepEqual(chipRows(rows).at(-1), ['facet:10', '合作导演', [12]])
    assert.equal(rows[0].exclusive, true)
  })

  await test('cross filter toggles replace the pick inside a single-value facet', async () => {
    const places = crossInput({}).places
    const facetOf = id => places.get(id)?.facetId
    const isExclusive = facetId => facetId === 30
    const conds = [31, 11]
    // 不可交叉的「类型」：点另一个取值替换本行已选的，其余维度的条件不动
    assert.deepEqual(toggleCrossFilterCond(conds, 33, facetOf, isExclusive), [11, 33])
    assert.deepEqual(conds, [31, 11])
    // 同维度的历史深层标签一并去掉；普通标签条件不动
    assert.deepEqual(toggleCrossFilterCond([32, 40, 11], 34, facetOf, isExclusive), [40, 11, 34])
    // 再点已选的：去掉
    assert.deepEqual(toggleCrossFilterCond([11, 33], 33, facetOf, isExclusive), [11])
    // 可交叉的「导演」照旧追加一个「且」条件
    assert.deepEqual(toggleCrossFilterCond([11], 12, facetOf, isExclusive), [11, 12])
    assert.deepEqual(toggleCrossFilterCond([31], 40, facetOf, isExclusive), [31, 40])
    // 提示：不可交叉维度里没选的芯片点击是改为只看它
    const [genre] = buildCrossFilterRows(exclusiveInput({ conds: [33] }, OVERVIEW))
    const chip = id => genre.chips.find(item => item.tag.id === id)
    const poster = libraryWording('poster')
    assert.equal(describeCrossFilterChip(chip(31), poster, genre.exclusive),
      '库里共有 3 部影片带“剧情”。点击改为只看带“剧情”的影片（这一维度只能选一个）')
    assert.equal(describeCrossFilterChip(chip(33), poster, genre.exclusive), '库里共有 5 部影片带“喜剧”。点击去掉“喜剧”这个条件')
  })

  await test('cross filter bar renders single-value rows as radio groups and replaces the pick', async () => {
    const { tab, tags, library } = setup({ conds: [31] })
    tags.tags = [...TAGS, chipTag(33, '喜剧', 30)].map(tag => ({
      color: '#6366f1', ...tag, ...(tag.id === 30 ? { facet_multi: false } : {}),
    }))
    library.overviews = { 1: { total: 5, unsorted: 0, facets: { 30: { 31: 3, 33: 2 }, 10: {}, 20: {} } } }
    const { default: component } = await server.ssrLoadModule('/src/components/library/LibraryCrossFilter.vue')
    const ssrApp = createSSRApp(component, { library: library.libraries[0], view: tab.library }).use(getActivePinia()).use(ElementPlus)
    ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
    ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
    ssrApp.config.warnHandler = () => {}
    const markup = await renderToString(ssrApp)
    // 「类型」一行是单选组：芯片是 radio，已选的 aria-checked；可交叉的「导演」照旧是按下式按钮
    assert.equal((markup.match(/role="radiogroup"/g) ?? []).length, 1)
    assert.equal((markup.match(/role="radio"/g) ?? []).length, 2)
    assert.match(markup, /role="radio" aria-checked="true"[^>]*title="[^"]*去掉“剧情”/)
    assert.match(markup, /aria-pressed="false"[^>]*title="[^"]*张艺谋/)
    assert.match(markup, /title="取值不可交叉，这一行只能选一个"/)
    // 点「喜剧」：替换掉「剧情」，而不是再加一个必然 0 结果的「且」条件
    // 位置每次换成新对象：用取值器跟着标签页当前的位置，与组件里随 props 更新一致
    const { state, stop } = await setupActions('/src/components/library/LibraryCrossFilter.vue', {
      library: library.libraries[0], get view() { return tab.library },
    })
    try {
      state.toggle(33); await flush()
      assert.deepEqual([...tab.library.conds], [33])
      state.toggle(11); await flush()
      assert.deepEqual([...tab.library.conds], [33, 11])
      state.toggle(31); await flush()
      assert.deepEqual([...tab.library.conds], [11, 31])
    } finally { stop() }
  })

  await test('cross filter chips use individual value colors, including new values without files', async () => {
    const { tab, tags, library } = setup({ conds: [31] })
    tags.tags = [
      chipTag(30, '类型', null, { facet_kind: 'category', color: '#6366f1' }),
      chipTag(31, '剧情', 30, { color: '#16a34a' }),
      chipTag(33, '喜剧', 30, { color: '#e11d48' }),
      chipTag(34, '动作', 30),
    ]
    library.libraries[0].facet_ids = [30]
    library.overviews = { 1: { total: 3, unsorted: 0, facets: { 30: { 31: 3 } } } }
    const { default: component } = await server.ssrLoadModule('/src/components/library/LibraryCrossFilter.vue')
    const app = createSSRApp(component, { library: library.libraries[0], view: tab.library }).use(getActivePinia()).use(ElementPlus)
    const markup = await renderToString(app)
    // 同一行里，已选取值和刚创建的空取值都用自己的颜色，未设色的才沿用维度色。
    assert.match(markup, /<button[^>]*--fc:#16a34a[^>]*>\s*<span[^>]*>剧情</)
    assert.match(markup, /<button[^>]*--fc:#e11d48[^>]*>\s*<span[^>]*>喜剧</)
    assert.match(markup, /<button[^>]*--fc:#6366f1[^>]*>\s*<span[^>]*>动作</)
  })

  await test('cross filter bar hides values that share no entry with picks in other facets', async () => {
    const { store, tab, library } = setup()
    useTagStore().tags = [...TAGS, chipTag(13, '陈凯歌', 10)].map(tag => ({ color: '#6366f1', ...tag }))
    // 整库计数：张艺谋 4、冯小刚 1；陈凯歌、巩俐、剧情都还没有文件
    library.overviews = { 1: { total: 5, unsorted: 0, facets: { 10: { 11: 4, 12: 1 }, 30: {}, 20: {} } } }
    const { default: component } = await server.ssrLoadModule('/src/components/library/LibraryCrossFilter.vue')
    const render = async () => {
      const ssrApp = createSSRApp(component, { library: library.libraries[0], view: tab.library }).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      const markup = await renderToString(ssrApp)
      return {
        markup,
        names: [...markup.matchAll(/class="chip-name"[^>]*>([^<]*)</g)].map(match => match[1]),
        pressed: [...markup.matchAll(/aria-pressed="true"[\s\S]*?class="chip-name"[^>]*>([^<]*)</g)].map(match => match[1]),
      }
    }
    const first = await render()
    // 维度条顺序：类型、导演、演员；取值含 0 个文件的
    assert.deepEqual(first.names, ['剧情', '张艺谋', '冯小刚', '陈凯歌', '巩俐'])
    assert.deepEqual(first.pressed, [])
    assert.doesNotMatch(first.markup, /更多|收起/)
    assert.deepEqual([...first.markup.matchAll(/class="refine-label"[^>]*>([^<]*)</g)].map(match => match[1]), ['类型', '导演', '演员'])
    // 还没有文件的取值照常列出，只是画成「空」的样子
    assert.match(first.markup, /class="(?:[^"]* )?empty(?: [^"]*)?"[^>]*title="库里还没有带“剧情”的影片/)
    // 点选「冯小刚」，收窄结果还没到：先全列，只有选中态变化
    await store.setLibraryView({ conds: [12] })
    let next = await render()
    assert.deepEqual(next.names, first.names)
    assert.deepEqual(next.pressed, ['冯小刚'])
    // 结果到了：冯小刚的影片都没有类型，类型一行一个不剩，只留维度名（不写说明）；
    // 导演一行是它自己的条件，照旧全列（含还没有文件的陈凯歌），已选的仍是冯小刚；演员一行还有巩俐
    const lib = library.libraries[0]
    const preset = facets => { library.facetCounts = { [library.facetCountsKey(1, library.crossScopesOf(lib, tab.library))]: { facets } } }
    preset({ 30: {}, 20: { 21: 1 } })
    next = await render()
    assert.deepEqual(next.names, ['张艺谋', '冯小刚', '陈凯歌', '巩俐'])
    assert.deepEqual(next.pressed, ['冯小刚'])
    const labels = markup => [...markup.matchAll(/class="refine-label"[^>]*>([^<]*)</g)].map(match => match[1])
    assert.deepEqual(labels(next.markup), ['类型', '导演', '演员'])
    const genreRow = next.markup.slice(next.markup.indexOf('aria-label="类型"'), next.markup.indexOf('aria-label="导演"'))
    assert.doesNotMatch(genreRow, /<button|没有匹配的取值/)
    assert.doesNotMatch(next.markup, /refine-placeholder/)
    // 数字仍是整库计数
    assert.match(next.markup, /class="chip-name"[^>]*>张艺谋<\/span>[\s\S]*?class="n"[^>]*>4</)
    // 再加「剧情」：这组条件的结果还没到，也没有加载过别的可以先照着显示的：回到全列，两个已选都在
    await store.setLibraryView({ conds: [12, 31] })
    next = await render()
    assert.deepEqual(next.names, first.names)
    assert.equal(next.pressed.length, 2)
    // 结果到了：各行被别的维度的已选收窄，自己已选的不论命中与否都留着；演员一行一个不剩，只留维度名
    preset({ 30: {}, 10: { 12: 1 }, 20: {} })
    next = await render()
    assert.deepEqual(next.names, ['剧情', '冯小刚'])
    assert.deepEqual(next.pressed, ['剧情', '冯小刚'])
    assert.deepEqual(labels(next.markup), ['类型', '导演', '演员'])
    assert.doesNotMatch(next.markup.slice(next.markup.indexOf('aria-label="演员"')), /<button/)
    // 去掉全部条件：立即全列，留在缓存里的结果不再起作用
    await store.setLibraryView({ conds: [] })
    next = await render()
    assert.deepEqual(next.names, first.names)
    assert.deepEqual(labels(next.markup), ['类型', '导演', '演员'])
    assert.doesNotMatch(next.markup, /更多|收起/)
  })

  // ── 交叉筛选条的收窄结果：按「库 + 各组条件」缓存，旧响应只写自己的键 ──

  const snap = value => (value === undefined ? undefined : JSON.parse(JSON.stringify(value)))
  // 一组随手造的条件：store 只拿它当缓存键与请求体，不核对标签是否存在
  const scopesOf = id => [{ facet_ids: [10], tag_groups: [[id]] }]
  const countsOf = id => ({ facets: { 10: { 11: id } } })
  /**
   * 把收窄结果的接口换成手动放行的桩：每次请求记进 calls，由用例决定哪一个先回来。
   *
   * @returns calls 是各次请求（libraryId、请求体、resolve、reject），restore 恢复默认桩
   */
  const deferFacetCounts = () => {
    const calls = []
    libraryApi.facetCounts = (libraryId, body) => new Promise((resolve, reject) => {
      calls.push({ libraryId, body, resolve, reject })
    })
    return { calls, restore: () => { libraryApi.facetCounts = noFacetCounts } }
  }

  await test('cross filter scopes carry expanded tag groups and are only fetched once per revision', async () => {
    const { library, tab } = setup({ facetId: 30, valueId: 31, conds: [11] })
    const lib = library.libraries[0]
    // 取值页「剧情」加条件「张艺谋」：各行都看这一页的取值（含后代），张艺谋不收窄导演自己那一行
    assert.deepEqual(library.crossScopesOf(lib, tab.library), [
      { facet_ids: [30, 20], tag_groups: [[11], [31, 32]] },
      { facet_ids: [10], tag_groups: [[31, 32]] },
    ])
    // 展开方式与文件列表的查询相同
    assert.deepEqual(library.tagGroupsOf(tab.library), [[31, 32], [11]])
    // 未整理清单、没有条件、取值墙：没有哪一行要收窄
    const at = view => ({ ...defaultLibraryView(), libraryId: 1, ...view })
    assert.deepEqual(library.crossScopesOf(lib, at({ unsorted: true })), [])
    assert.deepEqual(library.crossScopesOf(lib, at({ unsorted: true, facetId: 30 })), [])
    assert.deepEqual(library.crossScopesOf(lib, at({})), [])
    assert.deepEqual(library.crossScopesOf(lib, at({ facetId: 30 })), [])
    // 键只取决于库与各组条件
    const A = scopesOf(1)
    assert.equal(library.facetCountsKey(1, A), library.facetCountsKey(1, scopesOf(1)))
    assert.notEqual(library.facetCountsKey(1, A), library.facetCountsKey(2, A))
    assert.notEqual(library.facetCountsKey(1, A), library.facetCountsKey(1, scopesOf(2)))

    const calls = []
    libraryApi.facetCounts = async (libraryId, body) => { calls.push([libraryId, body]); return countsOf(calls.length) }
    try {
      // 没有要收窄的行：不请求，也没有结果
      assert.deepEqual(await library.loadFacetCounts(1, []), { facets: {} })
      assert.equal(library.facetCountsOf(1, []), undefined)
      assert.equal(calls.length, 0)
      // 第一次没有任何一份：各行先全列
      assert.equal(library.facetCountsOf(1, A), undefined)
      assert.deepEqual(snap(await library.loadFacetCounts(1, A)), countsOf(1))
      assert.deepEqual(calls, [[1, { scopes: A }]])
      assert.deepEqual(snap(library.facetCountsOf(1, A)), countsOf(1))
      // 同一代里再要：用缓存
      await library.loadFacetCounts(1, A)
      assert.equal(calls.length, 1)
      // 缓存代数变了：旧的先照常显示，重新请求后替换
      library.invalidate()
      assert.deepEqual(snap(library.facetCountsOf(1, A)), countsOf(1))
      await library.loadFacetCounts(1, A)
      assert.equal(calls.length, 2)
      assert.deepEqual(snap(library.facetCountsOf(1, A)), countsOf(2))
      await library.loadFacetCounts(1, A, true)
      assert.equal(calls.length, 3)
      // 别的库各有各的，不拿这个库的结果凑数
      assert.equal(library.facetCountsOf(2, A), undefined)
    } finally { libraryApi.facetCounts = noFacetCounts }

    // 同一代里同一组条件正在取：等那一次，不另发请求
    const { calls: pending, restore } = deferFacetCounts()
    try {
      const B = scopesOf(2)
      const both = [library.loadFacetCounts(1, B), library.loadFacetCounts(1, B)]
      assert.equal(pending.length, 1)
      pending[0].resolve(countsOf(20))
      assert.deepEqual(snap(await Promise.all(both)), [countsOf(20), countsOf(20)])
    } finally { restore() }
  })

  await test('cross filter counts for the current picks land even when another reply arrives first', async () => {
    const { library } = setup()
    const { calls, restore } = deferFacetCounts()
    const A = scopesOf(1), B = scopesOf(2)
    try {
      // 条件 A 在途 → 切到 B → 切回 A（复用在途的那次）
      const first = library.loadFacetCounts(1, A)
      const other = library.loadFacetCounts(1, B)
      const again = library.loadFacetCounts(1, A)
      assert.deepEqual(calls.map(call => snap(call.body.scopes)), [A, B])
      // B 先到：写进它自己的键，不能把 A 的在途请求忘掉；眼下要的是 A，也不拿 B 的结果收窄
      calls[1].resolve(countsOf(2)); await other
      assert.deepEqual(snap(library.facetCountsOf(1, B)), countsOf(2))
      assert.equal(library.facetCountsOf(1, A), undefined)
      // A 后到：当前条件拿到的是 A 自己的结果
      calls[0].resolve(countsOf(1))
      assert.deepEqual(snap(await Promise.all([first, again])), [countsOf(1), countsOf(1)])
      assert.deepEqual(snap(library.facetCountsOf(1, A)), countsOf(1))
      assert.deepEqual(snap(library.facetCountsOf(1, B)), countsOf(2))
      assert.equal(calls.length, 2)
    } finally { restore() }
  })

  await test('cross filter falls back to the last picks that were shown, never to a late reply for older ones', async () => {
    const { library } = setup()
    const { calls, restore } = deferFacetCounts()
    const A = scopesOf(1), B = scopesOf(2), C = scopesOf(3), D = scopesOf(4)
    try {
      // 慢的 A、快的 B，眼下要的是 B
      const slow = library.loadFacetCounts(1, A)
      const quick = library.loadFacetCounts(1, B)
      calls[1].resolve(countsOf(2)); await quick
      assert.deepEqual(snap(library.facetCountsOf(1, B)), countsOf(2))
      // A 晚到：只写它自己的键，不改「先照哪一份显示」
      calls[0].resolve(countsOf(1)); await slow
      assert.deepEqual(snap(library.facetCountsOf(1, A)), countsOf(1))
      // 再要 C（在途）：先照 B 显示，而不是更旧的 A
      const third = library.loadFacetCounts(1, C)
      assert.deepEqual(snap(library.facetCountsOf(1, C)), countsOf(2))
      // 回退只在同一个库里找
      assert.equal(library.facetCountsOf(2, C), undefined)
      calls[2].resolve(countsOf(3)); await third
      assert.deepEqual(snap(library.facetCountsOf(1, C)), countsOf(3))
      // 切回已有结果的 A（不再请求）：眼前显示的就是它，之后新条件的结果没到时照它显示
      await library.loadFacetCounts(1, A)
      assert.equal(calls.length, 3)
      const fourth = library.loadFacetCounts(1, D)
      assert.deepEqual(snap(library.facetCountsOf(1, D)), countsOf(1))
      // 等 D 的时候切回 C：D 到了也不顶替眼前的 C
      await library.loadFacetCounts(1, C)
      calls[3].resolve(countsOf(4)); await fourth
      const fifth = library.loadFacetCounts(1, scopesOf(5))
      assert.deepEqual(snap(library.facetCountsOf(1, scopesOf(5))), countsOf(3))
      calls[4].resolve(countsOf(5)); await fifth
    } finally { restore() }
  })

  await test('cross filter lists every value when its counts fail with nothing older to show, and retries later', async () => {
    const { library } = setup()
    const B = scopesOf(2), C = scopesOf(3)
    let calls = 0, fail = false
    libraryApi.facetCounts = async (libraryId, body) => {
      calls++
      if (fail) throw new Error('offline')
      return countsOf(body.scopes[0].tag_groups[0][0])
    }
    try {
      await library.loadFacetCounts(1, B)
      // 取不到、这组条件又没有旧结果：记一份空结果（各行全列），不让 B 的结果一直挂在 C 上
      fail = true
      await assert.rejects(library.loadFacetCounts(1, C), /offline/)
      assert.deepEqual(snap(library.facetCountsOf(1, C)), { facets: {} })
      assert.deepEqual(snap(library.facetCountsOf(1, B)), countsOf(2))
      // 空结果不算取到过：下一次仍会请求
      await assert.rejects(library.loadFacetCounts(1, C), /offline/)
      assert.equal(calls, 3)
      fail = false
      await library.loadFacetCounts(1, C)
      assert.equal(calls, 4)
      assert.deepEqual(snap(library.facetCountsOf(1, C)), countsOf(3))
      // 有旧结果时失败：旧的照常显示
      library.invalidate(); fail = true
      await assert.rejects(library.loadFacetCounts(1, C), /offline/)
      assert.deepEqual(snap(library.facetCountsOf(1, C)), countsOf(3))
    } finally { libraryApi.facetCounts = noFacetCounts }
  })

  await test('cross filter keeps the latest 24 counts without dropping a reply that is still on its way', async () => {
    const { library } = setup()
    let calls = 0, release
    libraryApi.facetCounts = (libraryId, body) => {
      calls++
      const id = body.scopes[0].tag_groups[0][0]
      // 100 这一组慢：留到别的都写完之后再回来
      return id === 100 ? new Promise(resolve => { release = () => resolve(countsOf(id)) }) : Promise.resolve(countsOf(id))
    }
    try {
      const slow = library.loadFacetCounts(1, scopesOf(100))
      for (let id = 1; id <= 25; id++) await library.loadFacetCounts(1, scopesOf(id))
      const has = id => library.facetCountsKey(1, scopesOf(id)) in library.facetCounts
      // 只留最近写入的 24 份，最早的那份丢掉
      assert.equal(Object.keys(library.facetCounts).length, 24)
      assert.deepEqual([has(1), has(2), has(25)], [false, true, true])
      // 淘汰不牵连在途的请求：它回来时照常落地
      release(); await slow
      assert.deepEqual(snap(library.facetCountsOf(1, scopesOf(100))), countsOf(100))
      assert.equal(Object.keys(library.facetCounts).length, 24)
      assert.deepEqual([has(2), has(3), has(100)], [false, true, true])
      // 被丢掉的那份再用到时重新请求
      assert.equal(calls, 26)
      await library.loadFacetCounts(1, scopesOf(1))
      assert.equal(calls, 27)
      assert.deepEqual(snap(library.facetCounts[library.facetCountsKey(1, scopesOf(1))]), countsOf(1))
      // 仍在缓存里的不重取
      await library.loadFacetCounts(1, scopesOf(25))
      assert.equal(calls, 27)
    } finally { libraryApi.facetCounts = noFacetCounts }
  })

  await test('cross filter never evicts the counts in use, and re-requests an evicted key after a failed reload', async () => {
    const { library } = setup()
    let calls = 0, release, failing = false
    libraryApi.facetCounts = (libraryId, body) => {
      calls++
      const id = body.scopes[0].tag_groups[0][0]
      if (failing) return Promise.reject(new Error('sidecar busy'))
      return id === 100 ? new Promise(resolve => { release = () => resolve(countsOf(id)) }) : Promise.resolve(countsOf(id))
    }
    try {
      // 缓存满 24 份，1 是最早写入的
      for (let id = 1; id <= 24; id++) await library.loadFacetCounts(1, scopesOf(id))
      // 要一份新的（在途），随即回到 1（命中缓存，不重写）；新的那份晚到时不能把正在用的 1 挤掉
      const slow = library.loadFacetCounts(1, scopesOf(100))
      await library.loadFacetCounts(1, scopesOf(1))
      assert.equal(calls, 25)
      release(); await slow
      assert.deepEqual(snap(library.facetCountsOf(1, scopesOf(1))), countsOf(1))
      const has = id => library.facetCountsKey(1, scopesOf(id)) in library.facetCounts
      // 丢的是没人用的最早一份
      assert.deepEqual([has(1), has(2), has(3), has(100)], [true, false, true, true])
      assert.equal(Object.keys(library.facetCounts).length, 24)

      // 被淘汰过的 2 重取失败：记一份空结果（各行全列），但不算这一代已取到，后端恢复后照常重取
      failing = true
      await assert.rejects(library.loadFacetCounts(1, scopesOf(2)))
      assert.deepEqual(snap(library.facetCountsOf(1, scopesOf(2))), { facets: {} })
      failing = false
      const before = calls
      await library.loadFacetCounts(1, scopesOf(2))
      assert.equal(calls, before + 1)
      assert.deepEqual(snap(library.facetCountsOf(1, scopesOf(2))), countsOf(2))
    } finally { libraryApi.facetCounts = noFacetCounts }
  })

  await test('deleting a library drops its cross filter counts, including replies still on their way', async () => {
    const { tab, library } = setup()
    library.libraries = [...library.libraries, { ...LIBRARY, id: 2, name: '剧集', position: 1, roots: ['A/series'], facet_ids: [10] }]
    tab.library = { ...defaultLibraryView(), libraryId: 2 }
    const A = scopesOf(1), B = scopesOf(2), C = scopesOf(3)
    libraryApi.facetCounts = async (libraryId, body) => countsOf(body.scopes[0].tag_groups[0][0])
    await library.loadFacetCounts(1, A)
    await library.loadFacetCounts(2, A)
    const { calls, restore } = deferFacetCounts()
    libraryApi.remove = async () => ({ success: true, deleted_facet_ids: [], deleted_tag_ids: [], unlinked_files: 0 })
    try {
      const landing = library.loadFacetCounts(1, B)
      const failing = library.loadFacetCounts(1, C)
      await library.removeLibrary(1)
      const keys = () => Object.keys(library.facetCounts)
      assert.deepEqual(keys(), [library.facetCountsKey(2, A)])
      assert.equal(library.facetCountsOf(1, A), undefined)
      // 删除前发出的请求回来了（成功或失败）：库已经不在，什么都不记
      calls[0].resolve(countsOf(2)); await landing
      calls[1].reject(new Error('offline')); await assert.rejects(failing, /offline/)
      assert.deepEqual(keys(), [library.facetCountsKey(2, A)])
      assert.deepEqual(snap(library.facetCountsOf(2, A)), countsOf(1))
      await flush()
    } finally { restore() }
  })

  await test('library view asks for cross filter counts when the picks or the cache revision change', async () => {
    const { store, tab, library } = setup()
    const restoreCounts = stubLibraryCounts()
    const bodies = []
    libraryApi.facetCounts = async (libraryId, body) => { bodies.push([libraryId, snap(body)]); return { facets: {} } }
    const settle = async () => { await nextTick(); await flush() }
    const { stop } = await setupActions('/src/components/library/LibraryView.vue')
    try {
      const lib = library.libraries[0]
      // 没有条件：不请求
      await settle()
      assert.equal(bodies.length, 0)
      // 选了「张艺谋」：请求一次，请求体就是各行要看的条件，不带搜索词与类型
      await store.setLibraryView({ conds: [11] }); await settle()
      assert.equal(bodies.length, 1)
      assert.deepEqual(bodies[0], [1, { scopes: [{ facet_ids: [30, 20], tag_groups: [[11]] }] }])
      assert.deepEqual(bodies[0][1].scopes, library.crossScopesOf(lib, tab.library))
      // 搜索词与类型筛选不参与：改了也不重取
      tab.searchText = '红'; await settle()
      assert.equal(bodies.length, 1)
      // 条件变了：再请求一次
      await store.setLibraryView({ conds: [11, 31] }); await settle()
      assert.equal(bodies.length, 2)
      assert.deepEqual(bodies[1][1].scopes, [
        { facet_ids: [30], tag_groups: [[11]] },
        { facet_ids: [10], tag_groups: [[31, 32]] },
        { facet_ids: [20], tag_groups: [[11], [31, 32]] },
      ])
      // 标签或文件有变化（缓存代数加一）：按同样的条件重取
      library.invalidate(); await settle()
      assert.equal(bodies.length, 3)
      assert.deepEqual(bodies[2], bodies[1])
      // 取值页：这一页的取值也算条件，每一行都看它
      await store.setLibraryView({ facetId: 10, valueId: 12, conds: [] }); await settle()
      assert.equal(bodies.length, 4)
      assert.deepEqual(bodies[3][1].scopes, [{ facet_ids: [30, 10, 20], tag_groups: [[12]] }])
      // 取值墙、未整理清单、去掉全部条件：不请求
      await store.setLibraryView({ facetId: 10, valueId: null, conds: [] }); await settle()
      await store.setLibraryView({ facetId: null, valueId: null, conds: [], unsorted: true }); await settle()
      await store.setLibraryView({ facetId: null, valueId: null, conds: [], unsorted: false }); await settle()
      assert.equal(bodies.length, 4)
      // 范围目录被删光：整块换成引导，带着条件也不请求
      library.libraries[0].roots = []
      await store.setLibraryView({ conds: [11] }); await settle()
      assert.equal(bodies.length, 4)
      // 重新选了范围：照常请求（这组条件上一次是在缓存代数变化之前取的，已经过期）
      library.libraries[0].roots = ['A/movies']; await settle()
      assert.equal(bodies.length, 5)
      assert.deepEqual(bodies[4], bodies[0])
    } finally { stop(); restoreCounts() }
  })

  await test('cross filter bar keeps a row for a facet without values, with no placeholder text', async () => {
    const { tab, library } = setup()
    // 「年代」维度刚建好，还没有任何取值
    useTagStore().tags = [...TAGS, { id: 50, name: '年代', parent_id: null, facet_kind: 'category', file_count: 0, created_at: '', color: '#e11d48' }]
    library.libraries[0].facet_ids.push(50)
    library.overviews = { 1: { total: 5, unsorted: 0, facets: { 10: { 11: 4, 12: 1 }, 30: {}, 20: {}, 50: {} } } }
    const { default: component } = await server.ssrLoadModule('/src/components/library/LibraryCrossFilter.vue')
    const render = async view => {
      const ssrApp = createSSRApp(component, { library: library.libraries[0], view }).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      return renderToString(ssrApp)
    }
    const markup = await render(tab.library)
    // 芯片照旧；「年代」没有取值也出一行，只有维度名，右侧空着，没有「暂无取值」之类的说明
    assert.deepEqual([...markup.matchAll(/class="chip-name"[^>]*>([^<]*)</g)].map(match => match[1]), ['剧情', '张艺谋', '冯小刚', '巩俐'])
    assert.deepEqual([...markup.matchAll(/class="refine-label"[^>]*>([^<]*)</g)].map(match => match[1]), ['类型', '导演', '演员', '年代'])
    assert.match(markup, /aria-label="年代"[^>]*>(?:<!--[^>]*-->)*<\/div>/)
    assert.doesNotMatch(markup, /暂无取值|新建取值|refine-placeholder/)
  })

  await test('cross filter bar keeps the single-value facet row, empty, on its own value page', async () => {
    const { tab, library } = setup({ facetId: 30, valueId: 31 })
    useTagStore().tags = [...TAGS, chipTag(33, '喜剧', 30)].map(tag => ({
      color: '#6366f1', ...tag, ...(tag.id === 30 ? { facet_multi: false } : {}),
    }))
    library.overviews = { 1: { total: 5, unsorted: 0, facets: { 30: { 31: 3, 33: 2 }, 10: { 11: 4 }, 20: {} } } }
    const { default: component } = await server.ssrLoadModule('/src/components/library/LibraryCrossFilter.vue')
    const render = async () => {
      const ssrApp = createSSRApp(component, { library: library.libraries[0], view: tab.library }).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      return renderToString(ssrApp)
    }
    let markup = await render()
    // 「类型」一行排最后，标题是维度名；同维度的「喜剧」不列成芯片，右侧空着，不写任何占位说明
    assert.deepEqual([...markup.matchAll(/class="refine-label"[^>]*>([^<]*)</g)].map(match => match[1]), ['导演', '演员', '类型'])
    assert.doesNotMatch(markup, /兼属类型|>喜剧<|取值不可交叉<|refine-placeholder/)
    assert.doesNotMatch(markup.slice(markup.indexOf('aria-label="类型"')), /<button/)
    // 库只剩这一个维度：筛选条仍在，只有这一行
    library.libraries[0].facet_ids = [30]
    markup = await render()
    assert.match(markup, /class="library-cross-filter"/)
    assert.deepEqual([...markup.matchAll(/class="refine-label"[^>]*>([^<]*)</g)].map(match => match[1]), ['类型'])
  })

  await test('cross filter bar shows up for a library whose facets have no values yet, but not in the unsorted list', async () => {
    const { store, tab, library } = setup()
    // 新库只有两个空维度
    useTagStore().tags = [
      { id: 50, name: '年代', parent_id: null, facet_kind: 'category' },
      { id: 60, name: '地区', parent_id: null, facet_kind: 'category' },
    ].map(tag => ({ file_count: 0, created_at: '', color: '#6366f1', ...tag }))
    library.libraries[0].facet_ids = [50, 60]
    const { default: head } = await server.ssrLoadModule('/src/components/library/LibraryListHead.vue')
    const render = async () => {
      const ssrApp = createSSRApp(head).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      return renderToString(ssrApp)
    }
    // 维度都还没有取值：筛选条照样出，每个维度一行，只有维度名，不写占位说明；库已经有维度，不出「添加维度」
    let markup = await render()
    assert.match(markup, /class="library-cross-filter"/)
    assert.deepEqual([...markup.matchAll(/class="refine-label"[^>]*>([^<]*)</g)].map(match => match[1]), ['年代', '地区'])
    assert.doesNotMatch(markup, /暂无取值|refine-placeholder|<button[^>]*refine-chip/)
    assert.doesNotMatch(markup, /添加维度/)
    // 未整理清单：不出筛选条
    await store.setLibraryView({ unsorted: true })
    markup = await render()
    assert.doesNotMatch(markup, /library-cross-filter/)
    // 库没有维度：不出筛选条，只有「添加维度」提示条
    await store.setLibraryView({ unsorted: false })
    library.libraries[0].facet_ids = []
    markup = await render()
    assert.doesNotMatch(markup, /library-cross-filter/)
    assert.match(markup, /添加维度/)
  })

  // ── 未整理维度芯片条（UI-08-17） ──

  // 渲染一个组件为 HTML；props 原样传入
  const renderMarkup = async (path, props = {}) => {
    const { default: component } = await server.ssrLoadModule(path)
    const ssrApp = createSSRApp(component, props).use(getActivePinia()).use(ElementPlus)
    ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
    ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
    ssrApp.config.warnHandler = () => {}
    return renderToString(ssrApp)
  }

  await test('TASK-055: unsorted chips count each facet in rail order and toggle back to all missing', async () => {
    const { tab, library } = setup({ unsorted: true })
    library.overviews = { 1: { total: 5, unsorted: 3, unsorted_facets: { 30: 1, 10: 2, 20: 0 }, facets: {} } }
    const { state, stop } = await setupActions('/src/components/library/LibraryUnsortedFilter.vue', {
      library: library.libraries[0], get view() { return tab.library },
    })
    try {
      assert.deepEqual(state.facets.value.map(facet => facet.id), [30, 10, 20])
      assert.equal(state.totalCount.value, 3)
      assert.deepEqual([30, 10, 20, 99].map(id => state.countOf(id)), [1, 2, 0, 0])
      // 点一个维度：停在未整理清单里，只看缺这个维度的
      state.pick(10); await flush()
      assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: 10, valueId: null, conds: [], unsorted: true })
      // 换一个维度
      state.pick(20); await flush()
      assert.equal(tab.library.facetId, 20); assert.equal(tab.library.unsorted, true)
      // 再点已选中的维度：回到全部缺失
      state.pick(20); await flush()
      assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [], unsorted: true })
      // 已在全部缺失时点「全部缺失」：位置不变
      const before = tab.library
      state.pick(null); await flush()
      assert.equal(tab.library, before)
      state.pick(30); await flush()
      state.pick(null); await flush()
      assert.equal(tab.library.facetId, null); assert.equal(tab.library.unsorted, true)
      // 后端没给分维度的数（旧缓存、测试桩）：不显示数字
      library.overviews = { 1: { total: 5, unsorted: 3, facets: {} } }
      assert.equal(state.countOf(10), null)
      library.overviews = {}
      assert.equal(state.totalCount.value, null)
    } finally { stop() }
  })

  await test('TASK-055: unsorted chip bar renders chips, marks empty and picked ones, hides for one facet', async () => {
    const { tab, library } = setup({ unsorted: true, facetId: 10 })
    library.overviews = { 1: { total: 5, unsorted: 3, unsorted_facets: { 30: 1, 10: 2, 20: 0 }, facets: {} } }
    const path = '/src/components/library/LibraryUnsortedFilter.vue'
    const chipsOf = markup => [...markup.matchAll(/<button [^>]*>[\s\S]*?<\/button>/g)].map(([button]) => [
      button.match(/class="chip-name"[^>]*>([^<]*)</)?.[1],
      button.match(/class="n"[^>]*>(\d+)</)?.[1] ?? null,
      /aria-pressed="true"/.test(button),
      /class="[^"]*\bempty\b[^"]*"/.test(button),
      button.match(/title="([^"]*)"/)?.[1],
    ])
    let markup = await renderMarkup(path, { library: library.libraries[0], view: tab.library })
    assert.match(markup, /class="library-unsorted-filter" role="group" aria-label="按维度看未整理"/)
    assert.deepEqual(chipsOf(markup), [
      ['全部缺失', '3', false, false, '还缺任一维度的影片'],
      ['类型', '1', false, false, '还缺类型的影片'],
      ['导演', '2', true, false, '还缺导演的影片'],
      // 没有缺的维度：0、虚线边，仍是可点的按钮
      ['演员', '0', false, true, '还缺演员的影片'],
    ])
    // 画面样式的库换用词
    library.libraries[0].card_style = 'frame'
    markup = await renderMarkup(path, { library: library.libraries[0], view: tab.library })
    assert.match(markup, /title="还缺导演的视频"/)
    // 只有一个维度：与全部缺失等价，整排不显示
    library.libraries[0].facet_ids = [30]
    markup = await renderMarkup(path, { library: library.libraries[0], view: tab.library })
    assert.doesNotMatch(markup, /library-unsorted-filter|unsorted-chip/)
  })

  await test('TASK-055: unsorted list head shows the facet chips instead of the old hint and guess button', async () => {
    const { store, library } = setup({ unsorted: true })
    library.overviews = { 1: { total: 5, unsorted: 3, unsorted_facets: { 30: 1, 10: 2, 20: 0 }, facets: {} } }
    let markup = await renderMarkup('/src/components/library/LibraryListHead.vue')
    assert.match(markup, /class="library-unsorted-filter"/)
    assert.doesNotMatch(markup, /还缺少维度信息|从文件名识别|list-hint|library-cross-filter/)
    // 只有一个维度：什么都不显示，也不出「添加维度」提示
    library.libraries[0].facet_ids = [30]
    markup = await renderMarkup('/src/components/library/LibraryListHead.vue')
    assert.doesNotMatch(markup, /library-unsorted-filter|list-hint|添加维度/)
    // 离开未整理清单：照旧是交叉筛选条
    await store.setLibraryView({ unsorted: false })
    markup = await renderMarkup('/src/components/library/LibraryListHead.vue')
    assert.match(markup, /class="library-cross-filter"/)
    assert.doesNotMatch(markup, /library-unsorted-filter/)
  })

  await test('TASK-055: breadcrumbs and the empty text name the facet of a narrowed unsorted list', async () => {
    const { tab } = setup({ unsorted: true, facetId: 10 })
    const bar = await setupActions('/src/components/BrowserContextBar.vue')
    const empty = await setupActions('/src/components/library/LibraryListEmpty.vue')
    try {
      const crumbs = () => bar.state.libraryCrumbs.value.map(crumb => [crumb.key, crumb.label, !!crumb.go])
      assert.deepEqual(crumbs(), [['library', '电影', true], ['unsorted', '未整理', true], ['unsorted-facet', '缺导演', false]])
      assert.equal(empty.state.text.value, '这个媒体库里的影片都有导演了。')
      // 点「未整理」：回到全部缺失，仍在清单里
      bar.state.libraryCrumbs.value[1].go(); await flush()
      assert.deepEqual(plain(tab.library), { libraryId: 1, facetId: null, valueId: null, conds: [], unsorted: true })
      assert.deepEqual(crumbs(), [['library', '电影', true], ['unsorted', '未整理', false]])
      assert.equal(empty.state.text.value, '这个媒体库里的影片都整理好了。')
    } finally { bar.stop(); empty.stop() }
  })

  // ── 文件卡片与媒体卡片的封面：原比例规格填满封面框，不再有黑边，外观统一 ──

  await test('thumbnail URLs carry the requested size and default to the square one', async () => {
    const { thumbnailApi } = await server.ssrLoadModule('/src/api/thumbnails.ts')
    assert.match(thumbnailApi.getThumbnailUrl(1, 'medium-fit'), /\/api\/thumbnails\/1\?size=medium-fit(&|$)/)
    assert.match(thumbnailApi.getThumbnailUrl(1), /\/api\/thumbnails\/1\?size=medium(&|$)/)
    const byPath = new URL(thumbnailApi.getThumbnailUrlByPath('A/封面 1.jpg', 'medium-fit'), 'http://host/')
    assert.equal(byPath.pathname, '/api/thumbnails/by-path')
    assert.equal(byPath.searchParams.get('size'), 'medium-fit')
    assert.equal(byPath.searchParams.get('path'), 'A/封面 1.jpg')
    assert.equal(new URL(thumbnailApi.getThumbnailUrlByPath('A/a.jpg'), 'http://host/').searchParams.get('size'), 'medium')
  })

  // useThumbnail 用到 location 与定时器：换成可控的
  const withThumbnailEnv = async run => {
    const { apiClient } = await server.ssrLoadModule('/src/api/client.ts')
    const previous = { post: apiClient.post, setTimeout: globalThis.setTimeout, clearTimeout: globalThis.clearTimeout, warn: console.warn }
    const timers = new Map()
    let nextId = 1
    apiClient.post = async () => ({})
    globalThis.location = { href: 'http://localhost/' }
    globalThis.setTimeout = (callback, delay) => { const id = nextId++; timers.set(id, { callback, delay }); return id }
    globalThis.clearTimeout = id => { timers.delete(id) }
    try { console.warn = () => {}; await run(timers) } finally {
      apiClient.post = previous.post
      globalThis.setTimeout = previous.setTimeout; globalThis.clearTimeout = previous.clearTimeout
      console.warn = previous.warn
      delete globalThis.location
    }
  }
  const loadEvent = (url, width, height) => ({ target: { currentSrc: new URL(url, 'http://localhost/').href, naturalWidth: width, naturalHeight: height } })

  await test('useThumbnail follows only its own size and treats only 1x1 as the pending placeholder', async () => {
    const { useThumbnail } = await server.ssrLoadModule('/src/composables/useThumbnail.ts')
    const { wsClient } = await server.ssrLoadModule('/src/api/websocket.ts')
    const { ref } = await import('vue')
    await withThumbnailEnv(async timers => {
      const scope = effectScope()
      const file = ref({ id: 3, name: 'a.mp4', path: 'A/a.mp4', size: 10, modified_at: 1, type: 'video', tag_ids: [] })
      const thumb = scope.run(() => useThumbnail(file, 'medium-fit'))
      try {
        const retryOf = () => Number(new URL(thumb.url.value, 'http://localhost/').searchParams.get('retry'))
        assert.match(thumb.url.value, /size=medium-fit/)
        const start = retryOf()
        // 方形规格的就绪事件与自己无关
        wsClient.emit('thumbnail_ready', { file_path: 'A/a.mp4', size: 'medium', success: true })
        assert.equal(retryOf(), start)
        wsClient.emit('thumbnail_ready', { file_path: 'A/a.mp4', size: 'medium-fit', success: true })
        assert.equal(retryOf(), start + 1)
        // 1×1 透明占位：保持等待并排一次重试
        thumb.onLoad(loadEvent(thumb.url.value, 1, 1))
        assert.equal(thumb.status.value, 'pending')
        const retry = [...timers.values()].find(timer => timer.delay === 1500)
        assert.ok(retry)
        retry.callback()
        assert.equal(retryOf(), start + 2)
        // 细长画面只有一边是 1 像素：是真图，就绪
        thumb.onLoad(loadEvent(thumb.url.value, 1, 240))
        assert.equal(thumb.status.value, 'ready')
        // 已经显示真图：同一身份的缩略图内容不变，就绪与失败的事件都不再理会，地址也不变
        const readyUrl = thumb.url.value
        wsClient.emit('thumbnail_ready', { file_path: 'A/a.mp4', size: 'medium-fit', success: true })
        wsClient.emit('thumbnail_ready', { file_path: 'A/a.mp4', size: 'medium-fit', success: false })
        assert.equal(thumb.status.value, 'ready')
        assert.equal(thumb.url.value, readyUrl)
        // 文件内容变化（modified_at 变了）：重置为等待，换新地址；这时生成失败的事件进入失败态
        file.value = { ...file.value, modified_at: 2 }
        await nextTick()
        assert.equal(thumb.status.value, 'pending')
        assert.notEqual(thumb.url.value, readyUrl)
        assert.match(thumb.url.value, /&v=2-10&/)
        wsClient.emit('thumbnail_ready', { file_path: 'A/a.mp4', size: 'medium-fit', success: false })
        assert.equal(thumb.status.value, 'error')
      } finally { scope.stop() }
    })
  })

  await test('useThumbnail keeps its state when the list hands over an equal new object', async () => {
    const { useThumbnail, resetThumbnailMemory } = await server.ssrLoadModule('/src/composables/useThumbnail.ts')
    const { ref } = await import('vue')
    await withThumbnailEnv(async timers => {
      const scope = effectScope()
      const file = ref({ id: 4, name: 'b.mp4', path: 'A/b.mp4', size: 20, modified_at: 5, type: 'video', tag_ids: [31] })
      const thumb = scope.run(() => useThumbnail(file, 'large-fit'))
      try {
        // 等待中（回过占位、排着重试）：换成内容相同的新对象，不清掉重试、不换地址
        thumb.onLoad(loadEvent(thumb.url.value, 1, 1))
        const pendingUrl = thumb.url.value
        const scheduled = timers.size
        file.value = { ...file.value, tag_ids: [31, 32] }
        await nextTick()
        assert.equal(thumb.url.value, pendingUrl)
        assert.equal(timers.size, scheduled)
        // 已就绪：清掉跨实例记忆后再换新对象，状态仍是就绪、地址不变（只靠身份比较，不靠记忆兜底）
        thumb.onLoad(loadEvent(thumb.url.value, 480, 270))
        const readyUrl = thumb.url.value
        resetThumbnailMemory()
        file.value = { ...file.value, name: 'b.mp4' }
        await nextTick()
        assert.equal(thumb.status.value, 'ready')
        assert.equal(thumb.url.value, readyUrl)
      } finally { scope.stop() }
    })
  })

  await test('rebuilt thumbnail consumers reuse a loaded address at once and skip placeholder ones', async () => {
    const { useThumbnail } = await server.ssrLoadModule('/src/composables/useThumbnail.ts')
    const { ref } = await import('vue')
    const retryOf = url => Number(new URL(url, 'http://localhost/').searchParams.get('retry'))
    await withThumbnailEnv(async () => {
      const make = file => {
        const scope = effectScope()
        return { scope, thumb: scope.run(() => useThumbnail(ref(file), 'large-fit')) }
      }
      // 载入过真图：卡片重建（滚动回收、列数变化）时第一帧就是就绪，地址与之前相同，浏览器直接从缓存出图
      const video = { id: 5, name: 'c.mp4', path: 'A/c.mp4', size: 30, modified_at: 1, type: 'video', tag_ids: [] }
      const first = make(video)
      first.thumb.onLoad(loadEvent(first.thumb.url.value, 480, 270))
      const loadedUrl = first.thumb.url.value
      first.scope.stop()
      const second = make({ ...video })
      assert.equal(second.thumb.status.value, 'ready')
      assert.equal(second.thumb.url.value, loadedUrl)
      // 同一文件换了规格不算同一张图
      const square = effectScope()
      const squareThumb = square.run(() => useThumbnail(ref({ ...video }), 'large'))
      assert.equal(squareThumb.status.value, 'pending')
      square.stop()
      // 记忆里的地址这次回的是透明占位（后端缓存被清理过）：退回等待，记忆作废，下一个消费者不再直接就绪
      second.thumb.onLoad(loadEvent(second.thumb.url.value, 1, 1))
      assert.equal(second.thumb.status.value, 'pending')
      second.scope.stop()
      const third = make({ ...video })
      assert.equal(third.thumb.status.value, 'pending')
      assert.ok(retryOf(third.thumb.url.value) > retryOf(loadedUrl))
      third.scope.stop()

      // 回过占位的地址：重建的消费者用更大的重试序号，不拿回浏览器缓存里的 1×1
      const image = { id: 6, name: 'd.jpg', path: 'A/d.jpg', size: 40, modified_at: 1, type: 'image', tag_ids: [] }
      const before = make(image)
      before.thumb.onLoad(loadEvent(before.thumb.url.value, 1, 1))
      const placeholderRetry = retryOf(before.thumb.url.value)
      before.scope.stop()
      const after = make({ ...image })
      assert.equal(after.thumb.status.value, 'pending')
      assert.ok(retryOf(after.thumb.url.value) > placeholderRetry)
      // 手动重试同样往上加序号
      after.thumb.retry()
      assert.ok(retryOf(after.thumb.url.value) > placeholderRetry + 1)
      after.scope.stop()
    })
  })

  await test('cover swap keeps the old picture under the new one and skips the fade on cache hits', async () => {
    const { useCoverSwap, FAST_LOAD_MS, STALE_HOLD_MS } = await server.ssrLoadModule('/src/composables/useCoverSwap.ts')
    const { ref } = await import('vue')
    await withThumbnailEnv(async timers => {
      let clock = 0
      const url = ref('/a.jpg')
      const status = ref('pending')
      const scope = effectScope()
      const swap = scope.run(() => useCoverSwap(url, status, () => clock))
      const staleTimer = () => [...timers.entries()].find(([, timer]) => timer.delay === 0 || timer.delay === STALE_HOLD_MS)
      try {
        // 第一次加载：就绪前没有图可显示；很快出图（命中缓存）不淡入
        assert.equal(swap.shown.value, false)
        assert.equal(swap.staleUrl.value, '')
        status.value = 'ready'
        clock = FAST_LOAD_MS / 2
        swap.present()
        assert.equal(swap.shown.value, true)
        assert.equal(swap.instant.value, true)

        // 换地址（例如设了新封面）：旧图垫在下面，不退回占位
        url.value = '/b.jpg'; status.value = 'pending'
        await nextTick()
        assert.equal(swap.staleUrl.value, '/a.jpg')
        assert.equal(swap.shown.value, false)
        assert.equal(swap.instant.value, false)
        // 新地址先回了透明占位、又换一次地址重试：垫的仍是最初那张
        url.value = '/b.jpg?retry=1'
        await nextTick()
        assert.equal(swap.staleUrl.value, '/a.jpg')
        // 状态就绪但还没 load：不换上
        status.value = 'ready'
        await nextTick()
        assert.equal(swap.shown.value, false)
        // 旧地址迟到的 load 不算
        swap.present({ currentSrc: 'http://localhost/b.jpg' })
        assert.equal(swap.shown.value, false)
        // 新图载入较慢：淡入，等淡入完成再撤掉旧图
        clock += FAST_LOAD_MS * 3
        swap.present({ currentSrc: 'http://localhost/b.jpg?retry=1' })
        assert.equal(swap.shown.value, true)
        assert.equal(swap.instant.value, false)
        assert.equal(swap.staleUrl.value, '/a.jpg')
        const [holdId, hold] = staleTimer()
        assert.equal(hold.delay, STALE_HOLD_MS)
        timers.delete(holdId); hold.callback()
        assert.equal(swap.staleUrl.value, '')

        // 解码完成才换上：decode 落地前旧图一直垫着
        url.value = '/c.jpg'
        await nextTick()
        let finishDecode
        const decoding = new Promise(resolve => { finishDecode = resolve })
        swap.present({ currentSrc: 'http://localhost/c.jpg', decode: () => decoding })
        assert.equal(swap.shown.value, false)
        assert.equal(swap.staleUrl.value, '/b.jpg?retry=1')
        clock += 1
        finishDecode(); await decoding; await nextTick()
        assert.equal(swap.shown.value, true)
        // 命中缓存：不淡入，旧图在下一轮就撤掉
        assert.equal(swap.instant.value, true)
        const [quickId, quick] = staleTimer()
        assert.equal(quick.delay, 0)
        timers.delete(quickId); quick.callback()
        assert.equal(swap.staleUrl.value, '')

        // 同一地址退回等待（记忆里出过真图，这次却是占位）：不算显示过，之后换地址也不拿它垫底
        status.value = 'pending'
        await nextTick()
        assert.equal(swap.shown.value, false)
        url.value = '/d.jpg'
        await nextTick()
        assert.equal(swap.staleUrl.value, '')

        // 加载失败：立即撤掉旧图，露出失败占位
        status.value = 'ready'; swap.present()
        url.value = '/e.jpg'; status.value = 'pending'
        await nextTick()
        assert.equal(swap.staleUrl.value, '/d.jpg')
        status.value = 'error'
        await nextTick()
        assert.equal(swap.staleUrl.value, '')
        assert.equal(swap.shown.value, false)

        // 没有封面可显示（地址变成空串）：不留旧图
        url.value = '/f.jpg'; status.value = 'ready'
        await nextTick(); swap.present()
        url.value = ''; status.value = 'pending'
        await nextTick()
        assert.equal(swap.staleUrl.value, '')
        assert.equal(swap.shown.value, false)
      } finally { scope.stop() }

      // 创建时已就绪（卡片重建、记忆里载入过）：第一帧就直接显示，也不淡入
      const rebuilt = effectScope()
      const again = rebuilt.run(() => useCoverSwap(ref('/a.jpg'), ref('ready'), () => 0))
      assert.equal(again.shown.value, true)
      assert.equal(again.instant.value, true)
      assert.equal(again.staleUrl.value, '')
      rebuilt.stop()
    })
  })

  await test('media cards fill the cover box with a fitted thumbnail', async () => {
    setup()
    const { default: component } = await server.ssrLoadModule('/src/components/library/MediaCard.vue')
    const video = { id: 9, name: '活着.mp4', path: 'A/movies/活着.mp4', size: 10, modified_at: 1, type: 'video', tag_ids: [], duration: 125 }
    // 渲染一张卡片；before 在组件 created 时拿到它的状态（模拟封面加载完成等）
    const render = async (props, before) => {
      const ssrApp = createSSRApp(component, { selected: false, width: 160, ...props }).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      let setupState
      ssrApp.mixin({ created() { if (this.$.type.__name === 'MediaCard') { setupState = this.$.setupState; before?.(setupState) } } })
      const markup = await renderToString(ssrApp)
      return { markup, state: setupState }
    }
    // 第一个带这个类名的元素的全部类名（排好序，SSR 输出里动态类与静态类的先后不固定）
    const classOf = (markup, name) => {
      for (const match of markup.matchAll(/<[a-z]+ ([^>]*)>/g)) {
        const classes = match[1].match(/class="([^"]*)"/)?.[1].split(' ').filter(Boolean) ?? []
        if (classes.includes(name)) return classes.sort()
      }
      return null
    }
    // 主图（不是换图时垫底的旧图）的全部类名，排好序
    const imgClasses = markup => markup.match(/<img (?![^>]*cover-stale)[^>]*class="([^"]*)"/)?.[1].split(' ').filter(Boolean).sort() ?? null
    await withThumbnailEnv(async () => {
      // 没有封面图的视频：用自己的缩略图，原比例规格 large-fit（与文件卡片同一份）
      let { markup, state } = await render({ file: video, variant: 'frame' })
      assert.match(state.coverUrl, /\/api\/thumbnails\/9\?size=large-fit&/)
      // 加载前：封面框是占位，只有 cover 一个类名；没有垫底旧图
      assert.deepEqual(classOf(markup, 'cover'), ['cover'])
      assert.match(markup, /class="cover-placeholder"/)
      assert.doesNotMatch(markup, /cover-stale/)
      // 不用懒加载：文件区按行虚拟化，懒加载只会推迟已缓存的图出图
      assert.doesNotMatch(markup, /<img [^>]*loading="lazy"/)
      // 根元素带共用外观类 th-card
      assert.ok(classOf(markup, 'media-card').includes('th-card'))
      // 结构：时长角标直接在封面框里，勾选角标是封面框的最后一个子元素，紧接着是片名
      const bare = markup.replace(/<!--[\s\S]*?-->/g, '')
      const cover = bare.slice(bare.indexOf('class="cover"'), bare.indexOf('class="card-title"'))
      assert.match(cover, /class="cover-time"[^>]*>2:05</)
      assert.match(bare, /class="cover-time"[^>]*>2:05<\/span><div class="cover-placeholder"[\s\S]*<\/div><div class="card-check"[^>]*>[\s\S]*?<\/svg><\/div><\/div><div class="card-title"/)
      assert.doesNotMatch(bare, /fitted|cover-frame|--cover-ratio/)

      // 有封面图：按路径取，同样是原比例规格 large-fit
      ;({ state } = await render({ file: { ...video, cover_path: 'A/movies/poster.jpg' }, variant: 'poster' }))
      const custom = new URL(state.coverUrl, 'http://localhost/')
      assert.equal(custom.pathname, '/api/thumbnails/by-path')
      assert.equal(custom.searchParams.get('size'), 'large-fit')

      // 16:9 的画面分别放进海报卡片与画面卡片：都直接铺满封面框（cover 居中裁剪），
      // 封面框的类名与几何不随画面比例变化，不再有 fitted / cover-frame / --cover-ratio
      const loaded = (width, height) => current => current.handleCoverLoad(loadEvent(current.coverUrl, width, height))
      let loadedUrl
      for (const variant of ['poster', 'frame']) {
        ;({ markup, state } = await render({ file: video, variant }, loaded(240, 135)))
        loadedUrl = state.coverUrl
        assert.doesNotMatch(markup, /class="cover-placeholder"/)
        assert.deepEqual(classOf(markup, 'cover'), ['cover'])
        assert.ok(imgClasses(markup).includes('ready'))
        assert.doesNotMatch(markup, /fitted|cover-frame|--cover-ratio/)
        assert.ok(classOf(markup, 'media-card').includes('th-card'))
      }
      // 卡片重建（滚动回收、列数变化、列表刷新换成新对象）：载入过的封面第一帧就直接显示，
      // 不经过占位、也不淡入，地址与上次相同（浏览器从缓存出图）
      ;({ markup, state } = await render({ file: { ...video }, variant: 'frame' }))
      assert.equal(state.coverShown, true)
      assert.equal(state.coverUrl, loadedUrl)
      assert.doesNotMatch(markup, /class="cover-placeholder"/)
      assert.deepEqual(imgClasses(markup), ['instant', 'ready'])
      assert.deepEqual(classOf(markup, 'cover'), ['cover'])
      // 1×1 的透明占位不算画面：仍是占位（记忆里载入过也一样，这条记忆随之作废）
      ;({ markup } = await render({ file: video, variant: 'frame' }, loaded(1, 1)))
      assert.deepEqual(classOf(markup, 'cover'), ['cover'])
      assert.match(markup, /class="cover-placeholder"/)

      // 加载失败：占位里有重试按钮；点了回到等待，换一个地址
      let firstUrl
      ;({ markup, state } = await render({ file: video, variant: 'frame' }, current => { firstUrl = current.coverUrl; current.handleCoverError() }))
      assert.match(markup, /class="cover-retry"[^>]*>预览失败，重试</)
      state.retryCover()
      assert.equal(state.coverFailed, false)
      assert.equal(state.coverShown, false)
      assert.notEqual(state.coverUrl, firstUrl)
      // 封面图加载失败同样可以重试，地址带上重试序号
      ;({ state } = await render({ file: { ...video, cover_path: 'A/movies/poster.jpg' }, variant: 'poster' }, current => current.handleCoverError()))
      assert.equal(state.coverFailed, true)
      state.retryCover()
      assert.equal(state.coverFailed, false)
      assert.match(state.coverUrl, /&retry=1$/)

      // 封面图载入过：卡片重建时同样直接显示，不经过占位
      const poster = { ...video, cover_path: 'A/movies/海报.jpg' }
      ;({ markup } = await render({ file: poster, variant: 'poster' }, loaded(400, 600)))
      assert.ok(imgClasses(markup).includes('ready'))
      ;({ markup, state } = await render({ file: { ...poster }, variant: 'poster' }))
      assert.equal(state.coverShown, true)
      assert.doesNotMatch(markup, /class="cover-placeholder"/)
      assert.deepEqual(imgClasses(markup), ['instant', 'ready'])
      // 封面图旧地址迟到的 load 不算新图就绪
      ;({ state } = await render(
        { file: { ...video, cover_path: 'A/movies/新海报.jpg' }, variant: 'poster' },
        current => current.handleCoverLoad(loadEvent('/api/thumbnails/by-path?path=old.jpg', 400, 600)),
      ))
      assert.equal(state.coverShown, false)
    })
  })

  await test('file cards share the media card look and fill the square cover with a fitted thumbnail', async () => {
    setup()
    const { default: component } = await server.ssrLoadModule('/src/components/FileCard.vue')
    const { fileCardHeight, GRID_COVER_SIZE, CARD_PADDING, CARD_GAP } = await server.ssrLoadModule('/src/utils/cardLayout.ts')
    const { MEDIA_CARD_PADDING, MEDIA_CARD_GAP } = await server.ssrLoadModule('/src/utils/libraryDisplay.ts')
    // 两种卡片共用取图规格与内边距、间隔；文件卡片总高 = 宽 + 间隔 8 + 文字区 40
    assert.equal(GRID_COVER_SIZE, 'large-fit')
    assert.equal(CARD_PADDING, MEDIA_CARD_PADDING)
    assert.equal(CARD_GAP, MEDIA_CARD_GAP)
    assert.equal(fileCardHeight(184), 232)
    const render = async (props, before) => {
      const ssrApp = createSSRApp(component, { selected: false, size: 184, ...props }).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      let setupState
      ssrApp.mixin({ created() { if (this.$.type.__name === 'FileCard') { setupState = this.$.setupState; before?.(setupState) } } })
      const markup = await renderToString(ssrApp)
      return { markup, state: setupState }
    }
    const rootClasses = markup => markup.match(/<div class="([^"]*file-card[^"]*)"/)?.[1].split(' ').sort() ?? []
    const video = { id: 7, name: 'b.mp4', path: 'A/b.mp4', size: 2048, type: 'video', modified_at: 1, tag_ids: [] }
    const doc = { id: 8, name: 'c.pdf', path: 'A/c.pdf', size: 1, type: 'doc', modified_at: 1, tag_ids: [] }
    await withThumbnailEnv(async () => {
      // 视频：取原比例规格 large-fit，加载前是占位；根元素带共用外观类，勾选角标在封面框里
      let { markup, state } = await render({ file: video })
      assert.match(markup, /<img [^>]*src="[^"]*\/api\/thumbnails\/7\?size=large-fit&/)
      assert.match(markup, /class="cover-placeholder"/)
      assert.deepEqual(rootClasses(markup), ['file-card', 'th-card'])
      assert.match(markup, /class="card-check"/)
      assert.match(markup, /class="card-title"[^>]*>b\.mp4</)
      assert.match(markup, /style="[^"]*padding:\s*6px;[^"]*gap:\s*8px/)
      assert.doesNotMatch(markup, /select-checkbox|loading-spinner|image-container/)
      // 载入真图：图片就绪，占位消失
      ;({ markup } = await render({ file: video }, current => current.handleImageLoad(loadEvent(current.thumbnailUrl, 480, 270))))
      assert.match(markup, /<img [^>]*class="[^"]*\bready\b/)
      assert.doesNotMatch(markup, /class="cover-placeholder"/)
      // 卡片重建（滚动回收、列数变化）：载入过的缩略图第一帧就直接显示，不经过占位、也不淡入
      ;({ markup, state } = await render({ file: { ...video } }))
      assert.match(markup, /<img [^>]*class="(ready instant|instant ready)"/)
      assert.doesNotMatch(markup, /class="cover-placeholder"|cover-stale/)
      // 文档没有画面：不渲染图片，也不拼缩略图地址
      ;({ markup, state } = await render({ file: doc }))
      assert.doesNotMatch(markup, /<img /)
      assert.equal(state.thumbnailUrl, '')
      assert.match(markup, /class="cover-placeholder"/)
      // 详情栏正在显示的那一项带 active；选中时勾选角标打勾
      ;({ markup } = await render({ file: video, selected: true, active: true }))
      assert.deepEqual(rootClasses(markup), ['active', 'file-card', 'selected', 'th-card'])
      // SSR 输出里静态类与动态类的先后不固定
      assert.match(markup, /class="(card-check checked|checked card-check)"/)
    })
  })

  // ── 设置弹窗与维度编辑浮层：不再选人物或分类 ──

  await test('UI-08-06: folder cover cells wait for their thumbnails and swap them in without re-entering the folder', async () => {
    const { useThumbnail } = await server.ssrLoadModule('/src/composables/useThumbnail.ts')
    const { wsClient } = await server.ssrLoadModule('/src/api/websocket.ts')
    const { ref } = await import('vue')
    await withThumbnailEnv(async timers => {
      // 目录拼图的封面文件只有 id、路径、大小与修改时间（没有 name / type / tag_ids），一样能取缩略图
      const scope = effectScope()
      const cell = ref({ id: 7, path: 'W/a/1.jpg', size: 1, modified_at: 1 })
      const thumb = scope.run(() => useThumbnail(cell, 'large-fit'))
      try {
        const retryOf = () => Number(new URL(thumb.url.value, 'http://localhost/').searchParams.get('retry'))
        assert.match(thumb.url.value, /\/api\/thumbnails\/7\?size=large-fit&/)
        assert.match(thumb.url.value, /&v=1-1&/)
        // 后端还没生成：回 1×1 透明占位，保持等待并排一次重试（以前的裸 <img> 会一直停在透明占位上）
        thumb.onLoad(loadEvent(thumb.url.value, 1, 1))
        assert.equal(thumb.status.value, 'pending')
        assert.ok([...timers.values()].some(timer => timer.delay === 1500))
        // 生成好了：按路径与规格对上 thumbnail_ready，立即换地址重新加载；别的规格的事件与它无关
        const before = retryOf()
        wsClient.emit('thumbnail_ready', { file_path: 'W/a/1.jpg', size: 'medium', success: true })
        assert.equal(retryOf(), before)
        wsClient.emit('thumbnail_ready', { file_path: 'W/a/1.jpg', size: 'large-fit', success: true })
        assert.equal(retryOf(), before + 1)
        thumb.onLoad(loadEvent(thumb.url.value, 480, 270))
        assert.equal(thumb.status.value, 'ready')
      } finally { scope.stop() }
    })
  })

  await test('UI-08-06: folder cards share the file card look, fill the cover without dark edges and select on click', async () => {
    const { default: component } = await server.ssrLoadModule('/src/components/FolderCard.vue')
    const dir = {
      name: '相册', path: 'W/相册', file_count: 3, cover_file_ids: [7, 8],
      cover_files: [{ id: 7, path: 'W/相册/1.jpg', size: 1, modified_at: 1 }, { id: 8, path: 'W/相册/sub/2.mp4', size: 2, modified_at: 1 }],
      cover_path: null,
    }
    const render = async props => {
      const ssrApp = createSSRApp(component, { dir, size: 184, ...props }).use(getActivePinia()).use(ElementPlus)
      ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
      ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
      ssrApp.config.warnHandler = () => {}
      return renderToString(ssrApp)
    }
    const rootClasses = markup => markup.match(/<div class="([^"]*folder-card[^"]*)"/)?.[1].split(' ').sort() ?? []
    await withThumbnailEnv(async () => {
      // 拼图：每格按 id 取原比例缩略图（与文件卡片同一规格），没有深色方形底
      let markup = await render()
      assert.deepEqual(rootClasses(markup), ['folder-card', 'th-card'])
      assert.match(markup, /class="cover-grid--2 cover-grid"|class="cover-grid cover-grid--2"/)
      assert.match(markup, /<img [^>]*src="[^"]*\/api\/thumbnails\/7\?size=large-fit&[^"]*v=1-1/)
      assert.match(markup, /<img [^>]*src="[^"]*\/api\/thumbnails\/8\?size=large-fit&/)
      assert.doesNotMatch(markup, /size=small/)
      assert.match(markup, /class="card-title"[^>]*>相册</)
      assert.match(markup, /3 项/)
      // 与文件卡片同一套内边距与间隔
      assert.match(markup, /style="[^"]*padding:\s*6px;[^"]*gap:\s*8px/)
      // 选中：浅色底与加深的描边（与详情栏正在显示的文件卡片同一外观）
      markup = await render({ selected: true })
      assert.deepEqual(rootClasses(markup), ['active', 'folder-card', 'selected', 'th-card'])
      // 自定义封面：按路径取原比例规格，单张铺满，不再拼图
      markup = await render({ dir: { ...dir, cover_path: 'W/相册/封面.jpg' } })
      const custom = markup.match(/<img [^>]*class="cover-custom[^"]*"[^>]*src="([^"]*)"|<img [^>]*src="([^"]*)"[^>]*class="cover-custom/)
      assert.ok(custom)
      const url = new URL((custom[1] ?? custom[2]).replace(/&amp;/g, '&'), 'http://localhost/')
      assert.equal(url.pathname, '/api/thumbnails/by-path')
      assert.equal(url.searchParams.get('size'), 'large-fit')
      assert.doesNotMatch(markup, /cover-grid/)
      // 空目录：文件夹图标
      markup = await render({ dir: { ...dir, cover_file_ids: [], cover_files: [] } })
      assert.match(markup, /class="el-icon cover-empty"|class="cover-empty el-icon"/)
      assert.doesNotMatch(markup, /<img /)
    })
    // 单击发出 select（BrowserView 延迟约 250ms 再选中，双击进入时取消），双击照旧进入
    const { readFile } = await import('node:fs/promises')
    const source = await readFile(new URL('../src/components/FolderCard.vue', import.meta.url), 'utf8')
    assert.match(source, /@click="emit\('select', dir, \$event\)"/)
    assert.match(source, /@dblclick="emit\('open', dir\)"/)
  })

  await test('UI-08-06: a newly set folder cover fades in over the mosaic and falls back to it when the file is gone', async () => {
    const { STALE_HOLD_MS } = await server.ssrLoadModule('/src/composables/useCoverSwap.ts')
    await withThumbnailEnv(async timers => {
      const props = reactive({
        dir: {
          name: 'a', path: 'W/a', file_count: 1, cover_file_ids: [7],
          cover_files: [{ id: 7, path: 'W/a/1.jpg', size: 1, modified_at: 1 }], cover_path: null,
        },
        cellSize: 'large-fit',
      })
      const { state, stop } = await setupActions('/src/components/FolderCover.vue', props)
      try {
        // 没有自定义封面：显示拼图；只有一格时它铺满整个封面框
        assert.equal(state.showGrid.value, true); assert.equal(state.customUrl.value, '')
        assert.equal(state.cellSizeOf(), 'large-fit')
        // 刚设上自定义封面：新封面还没载入、淡入之前，拼图垫在下面，不先退回空白
        props.dir.cover_path = 'W/a/x.jpg'
        await nextTick()
        assert.match(state.customUrl.value, /by-path/)
        assert.equal(state.showGrid.value, true)
        state.handleCustomLoad(loadEvent(state.customUrl.value, 300, 300))
        await nextTick()
        assert.equal(state.customShown.value, true)
        const hold = [...timers.entries()].find(([, timer]) => timer.delay === STALE_HOLD_MS || timer.delay === 0)
        assert.ok(hold)
        timers.delete(hold[0]); hold[1].callback()
        assert.equal(state.showGrid.value, false)
        // 封面文件丢了（载入失败）：退回拼图
        state.handleCustomError()
        await nextTick()
        assert.equal(state.customUrl.value, ''); assert.equal(state.showGrid.value, true)
      } finally { stop() }
      // 载入过的自定义封面：卡片重建（进出目录）时第一帧就直接显示，不淡入，也不垫拼图
      props.dir.cover_path = 'W/a/y.jpg'
      const first = await setupActions('/src/components/FolderCover.vue', props)
      first.state.handleCustomLoad(loadEvent(first.state.customUrl.value, 300, 300))
      first.stop()
      const rebuilt = await setupActions('/src/components/FolderCover.vue', props)
      try {
        assert.equal(rebuilt.state.customShown.value, true)
        assert.equal(rebuilt.state.customInstant.value, true)
        assert.equal(rebuilt.state.showGrid.value, false)
      } finally { rebuilt.stop() }
    })
  })

  await test('facet edit popover renders no person / category switch', async () => {
    const { default: component } = await server.ssrLoadModule('/src/components/library/FacetEditPopover.vue')
    const ssrApp = createSSRApp(component, {
      visible: true, anchor: null, facetKey: 10, name: '导演', pending: false,
      valueCount: 2, usedBy: ['电影'], othersUsing: [], busy: false, error: '',
    }).use(ElementPlus)
    ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
    ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
    ssrApp.config.warnHandler = () => {}
    const context = {}
    const markup = ((await renderToString(ssrApp, context)) + Object.values(context.teleports ?? {}).join(''))
      .replace(/<!--[\s\S]*?-->/g, '')
    assert.match(markup, /facet-edit/)
    assert.match(markup, /aria-label="维度名称"/)
    assert.doesNotMatch(markup, /class="seg"|维度类型|>人物<|>分类</)
  })

  await test('library dialog builds every new facet as a category and keeps built ones as they are', async () => {
    const { store, tags, library } = setup()
    store.activeTab.browseMode = 'all'
    folderApi.getTree = async () => emptyTree
    const restoreCounts = stubLibraryCounts()
    const previous = { update: tagApi.update, create: tagApi.create }
    library.openDialog()
    const { state, stop } = await setupActions('/src/components/library/LibraryDialog.vue')
    try {
      // 新建维度只有名字输入框，没有类型选择
      assert.equal(state.newFacetKind, undefined)
      state.newFacetName.value = '出品方'; state.addPendingFacet()
      state.newFacetName.value = '编剧'; state.addPendingFacet()
      const pending = state.candidates.value.filter(item => item.pending)
      assert.deepEqual(pending.map(item => [item.name, item.kind]), [['出品方', 'category'], ['编剧', 'category']])
      // 已有的人物维度照旧标作人物（芯片上的提示），弹窗里改不了
      assert.equal(state.candidates.value.find(item => item.key === 10).kind, 'person')
      const created = []
      tagApi.create = async body => { created.push(body); return { id: 70 + created.length, file_count: 0, created_at: '', ...body } }
      // 待建的维度加进来就是选上的
      assert.equal(state.draft.facets.filter(key => typeof key === 'string').length, 2)
      state.draft.name = '纪录片'
      state.draft.roots = ['A']
      const libraryCreate = libraryApi.create
      libraryApi.create = async body => ({ id: 9, position: 1, icon: null, ...body })
      try { await state.save() } finally { libraryApi.create = libraryCreate }
      assert.equal(state.error.value, '')
      assert.deepEqual(created.map(body => [body.name, body.facet_kind, body.icon, body.parent_id, body.workspace]), [
        ['出品方', 'category', undefined, null, undefined],
        ['编剧', 'category', undefined, null, undefined],
      ])
      assert.equal(tags.tagMap.get(10).facet_kind, 'person')
      await flush()
    } finally {
      stop()
      restoreCounts()
      tagApi.update = previous.update
      tagApi.create = previous.create
    }
  })

  await test('library dialog builds single-value facets and sends only the changed facet_multi', async () => {
    const { store, tags, library } = setup()
    store.activeTab.browseMode = 'all'
    folderApi.getTree = async () => emptyTree
    const restoreCounts = stubLibraryCounts()
    const previous = { update: tagApi.update, create: tagApi.create }
    library.openDialog()
    const { state, stop } = await setupActions('/src/components/library/LibraryDialog.vue')
    try {
      // 已建的维度：芯片按它的设置；新起名的维度默认可交叉
      tags.tags = tags.tags.map(tag => (tag.id === 20 ? { ...tag, facet_multi: false } : tag))
      assert.deepEqual(state.candidates.value.map(item => [item.key, item.multi]), [[10, true], [20, false], [30, true]])
      state.newFacetName.value = '年代'; state.addPendingFacet()
      const pendingKey = state.draft.facets.at(-1)
      assert.equal(state.candidates.value.find(item => item.key === pendingKey).multi, true)
      // 待建的维度在浮层里改为不可交叉：只改草稿
      state.openFacetEdit(pendingKey)
      await state.saveFacetEdit({ name: '年代', multi: false })
      assert.equal(state.candidates.value.find(item => item.key === pendingKey).multi, false)

      // 已建的维度：只改取值规则时请求只带 facet_multi；同名的历史维度不妨碍
      const updates = []
      tagApi.update = async (id, body) => { updates.push([id, body]); return { ...tags.tagMap.get(id), ...body } }
      state.openFacetEdit(10)
      await state.saveFacetEdit({ name: '导演', multi: false })
      assert.deepEqual(updates, [[10, { facet_multi: false }]])
      assert.equal(tags.tagMap.get(10).facet_multi, false)
      assert.equal(state.candidates.value.find(item => item.key === 10).multi, false)
      // 什么都没改：不发请求；只改名：只带名字；两样都改：都带上
      state.openFacetEdit(10)
      await state.saveFacetEdit({ name: '导演', multi: false })
      assert.equal(updates.length, 1)
      state.openFacetEdit(20)
      await state.saveFacetEdit({ name: '主演', multi: false })
      assert.deepEqual(updates.at(-1), [20, { name: '主演' }])
      state.openFacetEdit(30)
      await state.saveFacetEdit({ name: '题材', multi: false })
      assert.deepEqual(updates.at(-1), [30, { name: '题材', facet_multi: false }])

      // 保存：待建的不可交叉维度建成时带上 facet_multi: false
      const created = []
      tagApi.create = async body => { created.push(body); return { id: 70 + created.length, file_count: 0, created_at: '', ...body } }
      state.draft.name = '纪录片'
      state.draft.roots = ['A']
      const libraryCreate = libraryApi.create
      libraryApi.create = async body => ({ id: 9, position: 1, icon: null, ...body })
      try { await state.save() } finally { libraryApi.create = libraryCreate }
      assert.equal(state.error.value, '')
      assert.deepEqual(created.map(body => [body.name, body.facet_kind, body.facet_multi]), [['年代', 'category', false]])
      await flush()
    } finally {
      stop()
      restoreCounts()
      tagApi.update = previous.update
      tagApi.create = previous.create
    }
  })

  await test('detail media info marks single-value facets: change instead of add, warn on leftovers', async () => {
    const { store, tags, library } = setup()
    tags.tags = [...TAGS, { id: 33, name: '喜剧', parent_id: 30 }].map(tag => ({
      file_count: 0, created_at: '', color: '#6366f1', ...tag, ...(tag.id === 30 ? { facet_multi: false } : {}),
    }))
    await store.search()
    const file = { ...store.files[0], path: 'A/movies/a.mp4', tag_ids: [31, 33, 21, 40] }
    const { state, stop } = await setupActions(
      '/src/components/library/LibraryMetaSection.vue', { file, library: library.allLibraries[0], selectedCount: 1 }
    )
    try {
      const row = id => state.rows.value.find(item => item.facet.id === id)
      // 「类型」不可交叉，又带着两个取值（切换前留下的）：标出冲突，选择器也列出这两个，选一个即只保留它
      assert.deepEqual([row(30).exclusive, row(30).conflict, row(30).addText], [true, true, '更换'])
      assert.deepEqual(row(30).exclude, [21, 40])
      // 可交叉的「演员」照旧：写「添加」，已有的不再列出
      assert.deepEqual([row(20).exclusive, row(20).conflict, row(20).addText], [false, false, '添加'])
      assert.deepEqual(row(20).exclude, [31, 33, 21, 40])
      // 没有取值的不可交叉维度也写「添加」
      tags.tags = tags.tags.map(tag => (tag.id === 10 ? { ...tag, facet_multi: false } : tag))
      assert.deepEqual([row(10).exclusive, row(10).conflict, row(10).addText], [true, false, '添加'])
      // 选好新取值：替换了原有的才多说一句，并收起小弹窗、焦点回到「更换」按钮
      let focused = 0
      const anchor = { focus: () => { focused += 1 }, contains: () => false }
      state.openAdd(row(30).facet, anchor)
      assert.equal(state.addingTitle.value, '更换类型（现在是“剧情、喜剧”）')
      state.handleAssigned({
        tags: [], files: 1, name: '喜剧', created: false, replaced: 1, removedTagIds: [31],
      })
      assert.deepEqual(messages.at(-1), ['success', '已把类型换成“喜剧”'])
      assert.equal(state.addingFacet.value, null)
      await nextTick()
      assert.equal(focused, 1)
    } finally { stop() }

    const { default: component } = await server.ssrLoadModule('/src/components/library/LibraryMetaSection.vue')
    const ssrApp = createSSRApp(component, { file, library: library.allLibraries[0], selectedCount: 1 })
      .use(getActivePinia()).use(ElementPlus)
    ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
    ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
    ssrApp.config.warnHandler = () => {}
    const markup = await renderToString(ssrApp)
    assert.equal((markup.match(/class="mi-conflict"/g) ?? []).length, 1)
    assert.match(markup, /类型的取值不可交叉，请移除多余的/)
    assert.match(markup, />更换</)
  })

  await test('detail media info counts a value and its deep tags as one value of a single-value facet', async () => {
    const { store, tags, library } = setup()
    tags.tags = [...TAGS, { id: 33, name: '喜剧', parent_id: 30 }].map(tag => ({
      file_count: 0, created_at: '', color: '#6366f1', ...tag, ...(tag.id === 30 ? { facet_multi: false } : {}),
    }))
    await store.search()
    // 文件挂着取值「剧情」和它下面的历史深层标签「文艺片」：在不可交叉的「类型」下仍只有一个取值
    const props = reactive({
      file: { ...store.files[0], path: 'A/movies/a.mp4', tag_ids: [31, 32, 40] },
      library: library.allLibraries[0],
      selectedCount: 1,
    })
    const { state, stop } = await setupActions('/src/components/library/LibraryMetaSection.vue', props)
    try {
      const row = id => state.rows.value.find(item => item.facet.id === id)
      // 小块仍列出深层标签（可见、可移除），取值按所属取值去重；不标冲突
      assert.deepEqual(row(30).tags.map(tag => tag.id), [31, 32])
      assert.deepEqual(row(30).values.map(tag => tag.id), [31])
      assert.deepEqual([row(30).exclusive, row(30).conflict, row(30).addText], [true, false, '更换'])
      assert.deepEqual(row(30).exclude, [31, 32, 40])
      // 浮层标题只列去重后的取值名
      state.openAdd(row(30).facet, { focus() {}, contains: () => false })
      assert.equal(state.addingTitle.value, '更换类型（现在是“剧情”）')
      state.closeAdd()
      // 只挂着深层标签：它算在所属取值名下
      props.file = { ...props.file, tag_ids: [32] }
      assert.deepEqual([row(30).values.map(tag => tag.id), row(30).conflict, row(30).addText], [[31], false, '更换'])
      state.openAdd(row(30).facet, { focus() {}, contains: () => false })
      assert.equal(state.addingTitle.value, '更换类型（现在是“剧情”）')
      state.closeAdd()
      // 再加一个真正不同的取值「喜剧」：两个取值才算冲突，标题列出两个取值名（深层标签不另列）
      props.file = { ...props.file, tag_ids: [31, 32, 33] }
      assert.deepEqual([row(30).values.map(tag => tag.id), row(30).conflict], [[31, 33], true])
      assert.deepEqual(row(30).exclude, [])
      state.openAdd(row(30).facet, { focus() {}, contains: () => false })
      assert.equal(state.addingTitle.value, '更换类型（现在是“剧情、喜剧”）')
      state.closeAdd()
    } finally { stop() }

    // 渲染：取值和它的深层标签都显示成小块，不出冲突提示
    const markup = await renderMarkup('/src/components/library/LibraryMetaSection.vue', {
      file: { ...store.files[0], path: 'A/movies/a.mp4', tag_ids: [31, 32] }, library: library.allLibraries[0], selectedCount: 1,
    })
    assert.doesNotMatch(markup, /class="mi-conflict"|请移除多余的/)
    assert.match(markup, />剧情</)
    assert.match(markup, />文艺片</)
  })

  await test('detail media info adds values in a floating popover anchored to the add button', async () => {
    const { store, library } = setup()
    await store.search()
    const file = { ...store.files[0], path: 'A/movies/a.mp4', tag_ids: [31, 40] }
    const { state, stop } = await setupActions(
      '/src/components/library/LibraryMetaSection.vue', { file, library: library.allLibraries[0], selectedCount: 1 }
    )
    try {
      const row = id => state.rows.value.find(item => item.facet.id === id)
      let focused = 0
      const anchor = { focus: () => { focused += 1 }, contains: () => false }
      // 点「添加」：小弹窗贴着这个按钮打开，目标固定为这一个文件
      state.toggleAdd(row(20).facet, { currentTarget: anchor })
      assert.equal(state.addingFacet.value.id, 20)
      assert.equal(state.addAnchor.value.focus, anchor.focus)
      assert.deepEqual([...state.pickerFileIds.value], [1])
      assert.equal(state.addingRow.value.facet.id, 20)
      assert.equal(state.addingTitle.value, '添加演员')
      // 可交叉的维度：加上一个后小弹窗不关，可以接着加；新建的多说一句
      state.handleAssigned({ tags: [], files: 1, name: '葛优', created: true, replaced: 0, removedTagIds: [] })
      assert.deepEqual(messages.at(-1), ['success', '已新建演员“葛优”并添加'])
      assert.equal(state.addingFacet.value.id, 20)
      // 加上已有的取值：小块出现在行里就是反馈，不再提示
      const count = messages.length
      state.handleAssigned({ tags: [], files: 1, name: '巩俐', created: false, replaced: 0, removedTagIds: [] })
      assert.equal(messages.length, count)
      // 再点同一个按钮收起；点别的维度换成那一个
      state.toggleAdd(row(20).facet, { currentTarget: anchor })
      assert.equal(state.addingFacet.value, null)
      state.toggleAdd(row(10).facet, { currentTarget: anchor })
      assert.equal(state.addingTitle.value, '添加导演')
      // Esc（选择器发出 close）收起并把焦点还给按钮
      state.closeAdd(true); await nextTick()
      assert.equal(state.addingFacet.value, null); assert.equal(focused, 1)
      // 维度被移出这个库：小弹窗随之收起
      state.openAdd(row(10).facet, anchor)
      library.allLibraries[0].facet_ids = [30, 20]
      await nextTick()
      assert.equal(state.addingFacet.value, null)
    } finally { stop() }

    // 渲染（库里现在剩类型、演员两个维度）：「添加」按钮常驻、声明弹出的是对话框；行里不再内嵌选择器
    const { default: component } = await server.ssrLoadModule('/src/components/library/LibraryMetaSection.vue')
    const ssrApp = createSSRApp(component, { file, library: library.allLibraries[0], selectedCount: 1 })
      .use(getActivePinia()).use(ElementPlus)
    ssrApp.provide(ID_INJECTION_KEY, { prefix: 1, current: 0 })
    ssrApp.provide(ZINDEX_INJECTION_KEY, { current: 0 })
    ssrApp.config.warnHandler = () => {}
    const markup = await renderToString(ssrApp)
    assert.equal((markup.match(/aria-haspopup="dialog"/g) ?? []).length, 2)
    assert.doesNotMatch(markup, /class="value-picker/)
  })

  await test('value covers float next to the candidate or the chip under the pointer', async () => {
    const { store, library, tags } = setup()
    await store.search()
    // 选择器：刚打开、正在输入时不显示；鼠标移上去或方向键选到时才显示，新建项没有封面
    const picker = await setupActions('/src/components/library/ValuePicker.vue', {
      facet: tags.tagMap.get(20), fileIds: [1], exclude: [], mode: 'assign',
    })
    try {
      const { state } = picker
      const options = state.result.value.options
      assert.ok(options.length > 0 && options[0].tag)
      const key = name => ({ key: name, isComposing: false, keyCode: 0, preventDefault() {}, stopPropagation() {} })
      assert.equal(state.previewTag.value, null)
      state.pointAt(0)
      assert.equal(state.previewTag.value.id, options[0].tag.id)
      // 焦点离开选择器就收起
      state.handleFocusOut({ relatedTarget: null })
      assert.equal(state.previewTag.value, null)
      state.handleKeydown(key('ArrowDown'))
      assert.equal(state.previewTag.value.id, options[1 % options.length].tag.id)
      state.query.value = '没有这个人'; await nextTick()
      assert.equal(state.previewTag.value, null)
      state.pointAt(0)
      assert.equal(state.result.value.options[0].tag, null); assert.equal(state.previewTag.value, null)
    } finally { picker.stop() }

    // 合并时挑目标：选定后接着弹确认框，浮窗先收起
    const merge = await setupActions('/src/components/library/ValuePicker.vue', {
      facet: tags.tagMap.get(20), fileIds: [], exclude: [], mode: 'pick',
    })
    try {
      merge.state.pointAt(0)
      const target = merge.state.previewTag.value
      await merge.state.commit(merge.state.result.value.options[0])
      assert.deepEqual(merge.emitted.at(-1), ['pick', target])
      assert.equal(merge.state.previewTag.value, null)
    } finally { merge.stop() }

    // 详情栏：停在取值小块上时记着它；换了文件小块随之消失，浮窗不留在原处
    const props = reactive({
      file: { ...store.files[0], path: 'A/movies/a.mp4', tag_ids: [31, 40] }, library: library.allLibraries[0], selectedCount: 1,
    })
    const meta = await setupActions('/src/components/library/LibraryMetaSection.vue', props)
    try {
      const row = meta.state.rows.value.find(item => item.facet.id === 30)
      meta.state.hoveredChip.value = { tag: row.tags[0], facet: row.facet, el: {} }
      props.file = { ...props.file, tag_ids: [40] }; await nextTick()
      assert.equal(meta.state.hoveredChip.value, null)
    } finally { meta.stop() }

    // 与别处同一套封面：没有设置封面时是同一张灰底，图片载入失败也落到它
    const fs = await import('node:fs/promises')
    const popup = await fs.readFile(new URL('../src/components/library/ValueCoverPopup.vue', import.meta.url), 'utf8')
    assert.match(popup, /<CoverMosaic :files="\[\]" :cover-path="tag\.cover_path" \/>/)
    assert.match(popup, /pointer-events: none/)
  })

  await test('the value picker offers to create a new value under its own wording', async () => {
    const fs = await import('node:fs/promises')
    const read = path => fs.readFile(new URL(path, import.meta.url), 'utf8')
    assert.match(await read('../src/components/library/ValuePicker.vue'), /新建取值“\{\{ option\.name \}\}”/)
    const meta = await read('../src/components/library/LibraryMetaSection.vue')
    // 小弹窗不靠失焦关闭（点标题这类不可聚焦的地方会误关），只靠点在外面与 Esc
    assert.doesNotMatch(meta, /close-on-blur/)
    assert.match(meta, /popper-class="meta-value-popover"/)
  })

  await test('cover upload helpers find a pasted image and check it before uploading', async () => {
    const {
      imageFromClipboardData, checkCoverImage, uploadErrorText, isTextEditableTarget, isTextPaste, COVER_ACCEPT, MAX_COVER_BYTES,
    } = await server.ssrLoadModule('/src/utils/coverUpload.ts')
    // 能输入文字的目标：文本类 input（含未写 type 的、search）、textarea、contenteditable
    for (const target of [
      { tagName: 'INPUT', type: 'text' }, { tagName: 'input', type: 'search' }, { tagName: 'INPUT' },
      { tagName: 'TEXTAREA' }, { tagName: 'DIV', isContentEditable: true },
    ]) assert.equal(isTextEditableTarget(target), true, JSON.stringify(target))
    for (const target of [
      null, undefined, { tagName: 'BODY' }, { tagName: 'INPUT', type: 'checkbox' }, { tagName: 'INPUT', type: 'FILE' },
      { tagName: 'BUTTON' }, { tagName: 'DIV', isContentEditable: false },
    ]) assert.equal(isTextEditableTarget(target), false, JSON.stringify(target))
    // 按文字粘贴：目标能输入文字，且剪贴板有非空文字（Excel 单元格同时带一张位图也一样）
    const text = value => ({ getData: format => (format === 'text/plain' ? value : '') })
    const input = { tagName: 'INPUT', type: 'text' }
    assert.equal(isTextPaste(input, text('活着')), true)
    assert.equal(isTextPaste(input, text('  \n ')), false)
    assert.equal(isTextPaste(input, text('')), false)
    assert.equal(isTextPaste(input, null), false)
    assert.equal(isTextPaste(input, {}), false)
    assert.equal(isTextPaste({ tagName: 'BODY' }, text('活着')), false)
    const png = { name: 'shot.png', type: 'image/png', size: 10 }
    const jpg = { name: 'a.jpg', type: 'image/jpeg', size: 10 }
    // 截图：items 里的图片条目
    assert.equal(imageFromClipboardData({
      files: [], items: [{ kind: 'string', type: 'text/plain', getAsFile: () => null }, { kind: 'file', type: 'image/png', getAsFile: () => png }],
    }), png)
    // 只有文字：不拦截
    assert.equal(imageFromClipboardData({ files: [], items: [{ kind: 'string', type: 'text/plain', getAsFile: () => null }] }), null)
    assert.equal(imageFromClipboardData(null), null)
    // files 里有图片时优先用它
    assert.equal(imageFromClipboardData({
      files: [{ name: 'a.txt', type: 'text/plain', size: 1 }, jpg], items: [{ kind: 'file', type: 'image/png', getAsFile: () => png }],
    }), jpg)
    assert.equal(checkCoverImage({ type: 'text/plain', size: 10 }), '只能用图片做封面')
    assert.equal(checkCoverImage({ type: 'image/png', size: MAX_COVER_BYTES + 1 }), '图片太大，不能超过 20 MB')
    assert.equal(checkCoverImage({ type: 'image/png', size: 0 }), '图片是空的')
    assert.equal(checkCoverImage({ type: 'image/png', size: 10 }), '')
    // 类型未知（部分剪贴板来源不给 type）交给后端判断
    assert.equal(checkCoverImage({ type: '', size: 10 }), '')
    assert.match(COVER_ACCEPT, /image\/png/)
    assert.equal(uploadErrorText({ response: { status: 415, data: { detail: '不是能识别的图片' } } }), '不是能识别的图片')
    assert.equal(uploadErrorText({ response: { status: 413 } }), '图片太大，不能超过 20 MB')
    assert.equal(uploadErrorText(new Error('network')), '上传失败，请稍后重试')
  })

  await test('DLG-19: paste preview urls are local blobs and never throw on plain objects', async () => {
    const { makePreviewUrl, revokePreviewUrl, previewMetaText } = await server.ssrLoadModule('/src/utils/coverUpload.ts')
    // 测试里常用的普通对象不是真正的 Blob：返回空串，不抛错
    assert.equal(makePreviewUrl({ type: 'image/png', size: 1 }), '')
    const url = makePreviewUrl(new Blob(['x'], { type: 'image/png' }))
    assert.ok(url.startsWith('blob:'), url)
    revokePreviewUrl(url)
    revokePreviewUrl('')
    revokePreviewUrl(url)
    assert.equal(previewMetaText(0), '')
    assert.equal(previewMetaText(10), '1 KB')
    assert.equal(previewMetaText(250 * 1024, 1920, 1080), '1920 × 1080 · 250 KB')
    assert.equal(previewMetaText(3 * 1024 * 1024), '3.0 MB')
  })

  await test('DLG-19: paste preview stages, replaces, confirms and releases its blob urls', async () => {
    const { usePastePreview } = await server.ssrLoadModule('/src/composables/usePastePreview.ts')
    const created = [], revoked = []
    const previousCreate = URL.createObjectURL, previousRevoke = URL.revokeObjectURL
    URL.createObjectURL = () => { const url = `blob:test/${created.length}`; created.push(url); return url }
    URL.revokeObjectURL = url => { revoked.push(url) }
    const scope = effectScope()
    try {
      const preview = scope.run(() => usePastePreview())
      const a = { type: 'image/png', size: 2048 }, b = { type: 'image/png', size: 4096 }
      preview.stage(a)
      assert.equal(preview.pending.value.blob, a); assert.equal(preview.pending.value.url, 'blob:test/0')
      assert.equal(preview.previewMeta.value, '2 KB'); assert.equal(preview.previewBroken.value, false)
      // 解码完成补上尺寸
      preview.onPreviewLoad({ target: { naturalWidth: 640, naturalHeight: 360 } })
      assert.equal(preview.previewMeta.value, '640 × 360 · 2 KB')
      // 再粘贴一张：替换，旧地址随即释放
      preview.stage(b)
      assert.equal(preview.pending.value.blob, b); assert.deepEqual(revoked, ['blob:test/0'])
      // 确认失败：保留预览可以重试
      assert.equal(await preview.confirm(async () => false), false)
      assert.equal(preview.pending.value.blob, b)
      // 确认进行中：不接受取消与重复确认
      let release
      const running = preview.confirm(() => new Promise(resolve => { release = resolve }))
      assert.equal(preview.confirming.value, true)
      preview.cancel()
      assert.equal(await preview.confirm(async () => true), false)
      assert.equal(preview.pending.value.blob, b)
      // 确认进行中再粘贴：不替换正在上传的那张
      preview.stage(a)
      assert.equal(preview.pending.value.blob, b); assert.equal(created.length, 2)
      release(true)
      assert.equal(await running, true)
      assert.equal(preview.pending.value, null); assert.deepEqual(revoked, ['blob:test/0', 'blob:test/1'])
      // 没有预览时确认什么也不做
      let called = false
      assert.equal(await preview.confirm(async () => { called = true; return true }), false)
      assert.equal(called, false)
      // 取消：释放
      preview.stage(a); preview.cancel()
      assert.equal(preview.pending.value, null); assert.equal(revoked.at(-1), 'blob:test/2')
      // 解码失败：标出无法预览，仍保留待确认的图
      preview.stage(a); preview.onPreviewError()
      assert.equal(preview.previewBroken.value, true); assert.equal(preview.pending.value.blob, a)
      // 所在 scope 停止（组件卸载）：释放仍在预览的地址
      scope.stop()
      assert.equal(revoked.at(-1), 'blob:test/3'); assert.equal(revoked.length, 4)
    } finally {
      scope.stop()
      URL.createObjectURL = previousCreate; URL.revokeObjectURL = previousRevoke
    }
  })

  await test('cover picker uploads a chosen image at once and a pasted one only after confirming its preview', async () => {
    setup()
    const previous = libraryApi.uploadCover
    const uploads = []
    let failure = null
    libraryApi.uploadCover = async blob => {
      uploads.push(blob)
      if (failure) throw failure
      return { path: 'D:/data/covers/0123456789abcdef0123456789abcdef.png' }
    }
    const props = reactive({ modelValue: true, title: '更换封面', workspace: 'A', uploadable: true })
    const { state, emitted, stop } = await setupActions('/src/components/library/CoverPickerDialog.vue', props)
    try {
      const png = new Blob([new Uint8Array(10)], { type: 'image/png' })
      const picks = () => emitted.filter(item => item[0] === 'pick').length
      // 本地选择的图（uploadImage）直接上传、直接交出去
      assert.equal(await state.uploadImage(png), true)
      assert.deepEqual(emitted.at(-1), ['pick', 'D:/data/covers/0123456789abcdef0123456789abcdef.png'])
      assert.equal(state.uploading.value, false)

      // 粘贴：只拦截图片；文字原样交给输入框
      let prevented = 0
      const paste = items => ({ clipboardData: { files: [], items }, preventDefault: () => { prevented += 1 } })
      state.handlePaste(paste([{ kind: 'string', type: 'text/plain', getAsFile: () => null }]))
      assert.equal(prevented, 0); assert.equal(uploads.length, 1)
      // 粘贴的图片先进预览：本地 blob 地址，不上传、不改封面
      state.handlePaste(paste([{ kind: 'file', type: 'image/png', getAsFile: () => png }]))
      assert.equal(prevented, 1)
      await flush()
      assert.equal(uploads.length, 1); assert.equal(picks(), 1)
      assert.equal(state.pending.value.blob, png)
      assert.ok(state.pending.value.url.startsWith('blob:'), state.pending.value.url)
      // 预览期间工作区里的选择不接受（网格已藏起来，这里是双保险）
      state.handleWorkspacePick({ path: 'A/movies/poster.jpg' })
      assert.equal(picks(), 1)
      // 点「设为封面」才上传并交出去，预览随即清掉
      await state.confirmPending()
      assert.equal(uploads.length, 2); assert.equal(uploads[1], png); assert.equal(picks(), 2)
      assert.equal(state.pending.value, null)

      // 取消：不上传，回到选图
      state.handlePaste(paste([{ kind: 'file', type: 'image/png', getAsFile: () => png }]))
      assert.ok(state.pending.value)
      state.cancelPending()
      assert.equal(state.pending.value, null); assert.equal(uploads.length, 2)

      // 粘贴的不是能用的图：不进预览，就地说明
      state.handlePaste(paste([{ kind: 'file', type: 'image/png', getAsFile: () => new Blob([], { type: 'image/png' }) }]))
      assert.equal(state.pending.value, null); assert.equal(state.uploadError.value, '图片是空的')

      // 确认时后端拒绝：保留预览，说出原因，可以重试
      state.handlePaste(paste([{ kind: 'file', type: 'image/png', getAsFile: () => png }]))
      assert.equal(state.uploadError.value, '')
      failure = { response: { status: 415, data: { detail: '不是能识别的图片' } } }
      await state.confirmPending()
      assert.equal(state.uploadError.value, '不是能识别的图片')
      assert.equal(state.pending.value.blob, png); assert.equal(picks(), 2)
      failure = null
      await state.confirmPending()
      assert.equal(state.pending.value, null); assert.equal(picks(), 3)

      // 不是图片：不上传，就地说明
      assert.equal(await state.uploadImage({ type: 'text/plain', size: 10 }), false)
      assert.equal(state.uploadError.value, '只能用图片做封面'); assert.equal(uploads.length, 4)
      // 后端拒绝：说出原因，不交出路径
      failure = { response: { status: 415, data: { detail: '只支持 JPG、PNG、WebP、GIF、BMP 图片' } } }
      assert.equal(await state.uploadImage(png), false)
      assert.equal(state.uploadError.value, '只支持 JPG、PNG、WebP、GIF、BMP 图片')
      assert.equal(picks(), 3)
      failure = null

      // 上传进行中点了工作区里的图：不接受，免得两次选择互相覆盖
      let release
      libraryApi.uploadCover = () => new Promise(resolve => { release = resolve })
      const pending = state.uploadImage(png)
      assert.equal(state.uploading.value, true)
      state.handleWorkspacePick({ path: 'A/movies/poster.jpg' })
      assert.equal(picks(), 3)
      // 上传期间弹窗被关掉：不再替用户改封面；关掉时错误提示也清掉
      props.modelValue = false; await nextTick()
      release({ path: 'D:/data/covers/ffffffffffffffffffffffffffffffff.png' }); await pending
      assert.equal(picks(), 3)
      assert.equal(state.uploadError.value, '')
      // 平时选工作区里的图照常交出去
      props.modelValue = true; await nextTick()
      state.handleWorkspacePick({ path: 'A/movies/poster.jpg' })
      assert.deepEqual(emitted.at(-1), ['pick', 'A/movies/poster.jpg'])

      // 预览中关窗：预览清掉，下次打开从选图开始
      libraryApi.uploadCover = async blob => {
        uploads.push(blob)
        return { path: 'D:/data/covers/0123456789abcdef0123456789abcdef.png' }
      }
      state.handlePaste(paste([{ kind: 'file', type: 'image/png', getAsFile: () => png }]))
      assert.ok(state.pending.value)
      props.modelValue = false; await nextTick()
      assert.equal(state.pending.value, null)
      props.modelValue = true; await nextTick()

      // 没有「从剪贴板粘贴」按钮，只靠 Ctrl+V
      assert.equal('pasteFromClipboard' in state, false)
      assert.equal(state.uploadHint.value, 'Ctrl+V 粘贴图片')
    } finally { stop(); libraryApi.uploadCover = previous }
  })

  await test('cover crop math keeps the cover ratio, the anchor corner and the image bounds', async () => {
    const {
      initialCrop, moveCrop, resizeCrop, zoomCrop, cropOutputSize, cropOutputType, ratioText, maxCropSize, CROP_MIN_WIDTH,
    } = await server.ssrLoadModule('/src/utils/coverCrop.ts')
    const close = (rect, expected) => {
      for (const key of ['x', 'y', 'width', 'height']) assert.ok(Math.abs(rect[key] - expected[key]) < 1e-6, `${key}: ${rect[key]} != ${expected[key]}`)
    }
    // 横图裁 3:4：高度用满，水平居中
    close(initialCrop(1600, 900, 3 / 4), { x: (1600 - 675) / 2, y: 0, width: 675, height: 900 })
    // 竖图裁 16:9：宽度用满，垂直居中
    close(initialCrop(900, 1600, 16 / 9), { x: 0, y: (1600 - 506.25) / 2, width: 900, height: 506.25 })
    assert.deepEqual(maxCropSize(400, 400, 1), { width: 400, height: 400 })

    // 平移不出原图
    const start = { x: 100, y: 100, width: 300, height: 400 }
    close(moveCrop(start, -500, 50, 1000, 1000), { x: 0, y: 150, width: 300, height: 400 })
    close(moveCrop(start, 5000, 5000, 1000, 1000), { x: 700, y: 600, width: 300, height: 400 })

    // 拖右下角：左上角不动，保持 3:4
    const se = resizeCrop(start, 'se', 60, 0, 1000, 1000, 3 / 4)
    close(se, { x: 100, y: 100, width: 360, height: 480 })
    // 拖左上角往里：右下角不动
    const nw = resizeCrop(start, 'nw', 0, 80, 1000, 1000, 3 / 4)
    close(nw, { x: 160, y: 180, width: 240, height: 320 })
    assert.ok(Math.abs(nw.x + nw.width - 400) < 1e-6 && Math.abs(nw.y + nw.height - 500) < 1e-6)
    // 拖出原图：卡在对角固定时能放下的最大选框
    const big = resizeCrop(start, 'se', 5000, 5000, 1000, 1000, 3 / 4)
    close(big, { x: 100, y: 100, width: 675, height: 900 })
    // 往回拖过头：不小于最小宽度
    const tiny = resizeCrop(start, 'ne', -5000, 0, 1000, 1000, 3 / 4)
    assert.equal(tiny.width, CROP_MIN_WIDTH)
    assert.ok(Math.abs(tiny.y + tiny.height - 500) < 1e-6)

    // 滚轮缩放：以中心缩放，不超过最大选框，并挪回原图里
    close(zoomCrop(start, 0.5, 1000, 1000, 3 / 4), { x: 175, y: 200, width: 150, height: 200 })
    const zoomed = zoomCrop({ x: 600, y: 500, width: 300, height: 400 }, 10, 1000, 1000, 3 / 4)
    close(zoomed, { x: 250, y: 0, width: 750, height: 1000 })

    // 导出：长边不超过 1600，不放大
    assert.deepEqual(cropOutputSize({ x: 0, y: 0, width: 3000, height: 4000 }), { width: 1200, height: 1600 })
    assert.deepEqual(cropOutputSize({ x: 0, y: 0, width: 300, height: 400 }), { width: 300, height: 400 })
    assert.equal(cropOutputType('image/png'), 'image/png')
    assert.equal(cropOutputType('image/webp'), 'image/png')
    assert.equal(cropOutputType('image/jpeg'), 'image/jpeg')
    assert.equal(cropOutputType(''), 'image/jpeg')
    assert.equal(ratioText([3, 4]), '3:4')
  })

  await test('DLG-19: with a ratio every source goes through the cropper before uploading', async () => {
    setup()
    const { checkCropSource } = await server.ssrLoadModule('/src/utils/coverUpload.ts')
    // 裁剪素材的大小上限放宽到 200 MB，上传的是裁好的图
    assert.equal(checkCropSource({ type: 'image/png', size: 60 * 1024 * 1024 }), '')
    assert.equal(checkCropSource({ type: 'image/png', size: 201 * 1024 * 1024 }), '图片太大，不能超过 200 MB')
    assert.equal(checkCropSource({ type: 'text/plain', size: 3 }), '只能用图片做封面')

    const previousUpload = libraryApi.uploadCover
    const previousFetch = globalThis.fetch
    const uploads = []
    libraryApi.uploadCover = async blob => { uploads.push(blob); return { path: 'D:/data/covers/cropped.jpg' } }
    const fetched = []
    let failOriginal = false
    const png = new Blob([new Uint8Array(10)], { type: 'image/png' })
    const thumb = new Blob([new Uint8Array(6)], { type: 'image/webp' })
    globalThis.fetch = async url => {
      fetched.push(url)
      if (url.includes('/preview') && failOriginal) return { ok: false, status: 404 }
      // 超过裁剪素材上限的原图
      if (url.includes('/files/8/preview')) return { ok: true, blob: async () => ({ type: 'image/tiff', size: 300 * 1024 * 1024 }) }
      return { ok: true, blob: async () => (url.includes('/preview') ? png : thumb) }
    }
    const props = reactive({ modelValue: true, title: '更换封面', workspace: 'A', uploadable: true, ratio: [3, 4] })
    const { state, emitted, stop } = await setupActions('/src/components/library/CoverPickerDialog.vue', props)
    try {
      assert.equal(state.ratioLabel.value, '3:4')
      // 本地选择：先进裁剪，不直接上传
      state.handleFileChosen({ target: { files: [png], value: 'x' } })
      assert.equal(state.pending.value.blob, png)
      assert.equal(state.cropping.value, true)
      assert.equal(uploads.length, 0)
      // 选框还没出来（裁剪组件没挂上）：确认不上传
      await state.confirmPending()
      assert.equal(uploads.length, 0); assert.ok(state.pending.value)
      // 图片还在解码、选框还没就位：按钮不可点，确认也不报错
      const types = []
      const cropped = new Blob([new Uint8Array(4)], { type: 'image/png' })
      state.cropperRef.value = { ready: false, exportCrop: async type => { types.push(type); return cropped } }
      assert.equal(state.cropReady.value, false)
      await state.confirmPending()
      assert.equal(uploads.length, 0); assert.equal(state.uploadError.value, ''); assert.deepEqual(types, [])
      // 确认：按原图格式导出裁好的图，上传的是裁好的那张
      state.cropperRef.value = { ready: true, exportCrop: async type => { types.push(type); return cropped } }
      assert.equal(state.cropReady.value, true)
      await state.confirmPending()
      assert.deepEqual(types, ['image/png'])
      assert.deepEqual(uploads, [cropped])
      assert.deepEqual(emitted.at(-1), ['pick', 'D:/data/covers/cropped.jpg'])
      assert.equal(state.pending.value, null)
      // 裁不出来：说明一句，预览留着
      state.handleFileChosen({ target: { files: [png], value: 'x' } })
      state.cropperRef.value = { ready: true, exportCrop: async () => null }
      await state.confirmPending()
      assert.equal(state.uploadError.value, '裁剪失败，请换一张图片')
      assert.ok(state.pending.value)
      state.cancelPending()
      assert.equal(state.uploadError.value, '')

      // 工作区里选图：读原图进来裁剪，不直接交出路径
      const picks = emitted.filter(item => item[0] === 'pick').length
      state.handleWorkspacePick({ id: 5, path: 'A/movies/poster.tif' })
      assert.equal(state.loadingPick.value, true)
      assert.equal(state.uploadHint.value, '正在读取图片…')
      await flush()
      assert.match(fetched.at(-1), /\/api\/files\/5\/preview/)
      assert.equal(state.pending.value.blob, png)
      assert.equal(state.loadingPick.value, false)
      assert.equal(emitted.filter(item => item[0] === 'pick').length, picks)
      // 浏览器解不了原图的码：改用大号缩略图再裁
      state.handlePreviewError()
      await flush()
      assert.match(fetched.at(-1), /by-path\?path=A%2Fmovies%2Fposter\.tif&size=xl-fit/)
      assert.equal(state.pending.value.blob, thumb)
      assert.equal(state.previewBroken.value, false)
      // 缩略图也解不了：显示「无法预览」，不再裁剪，确认时原样上传
      state.handlePreviewError()
      assert.equal(state.previewBroken.value, true)
      assert.equal(state.cropping.value, false)
      await state.confirmPending()
      assert.equal(uploads.at(-1), thumb)

      // 原图取不到（没有入库的 id 或接口出错）：直接取大号缩略图
      failOriginal = true
      state.handleWorkspacePick({ id: 6, path: 'A/movies/b.jpg' })
      await flush(); await flush()
      assert.match(fetched.at(-1), /by-path\?path=A%2Fmovies%2Fb\.jpg&size=xl-fit/)
      assert.equal(state.pending.value.blob, thumb)
      // 原图超过裁剪素材上限：同样改用大号缩略图，不报错
      failOriginal = false
      state.cancelPending()
      state.handleWorkspacePick({ id: 8, path: 'A/scans/huge.tif' })
      await flush(); await flush()
      assert.match(fetched.at(-1), /by-path\?path=A%2Fscans%2Fhuge\.tif&size=xl-fit/)
      assert.equal(state.pending.value.blob, thumb)
      assert.equal(state.uploadError.value, '')
      // 关窗：预览与还在读的图一并作废
      state.cancelPending()
      state.handleWorkspacePick({ id: 7, path: 'A/movies/c.jpg' })
      props.modelValue = false; await nextTick(); await flush(); await flush()
      assert.equal(state.pending.value, null)
      assert.equal(state.loadingPick.value, false)
    } finally {
      stop(); libraryApi.uploadCover = previousUpload
      if (previousFetch) globalThis.fetch = previousFetch
      else delete globalThis.fetch
    }
  })

  await test('UI-08-12: the wall keeps new values and values whose last file was untagged', async () => {
    const { tags, library, tab } = setup({ facetId: 30 })
    const wall = reactive({
      library_id: 1, facet_id: 30, total: 1,
      values: [{ tag_id: 31, count: 1, cover_file_ids: [7] }],
    })
    const { state, stop } = await setupActions('/src/components/library/LibraryValueWall.vue', {
      library: library.libraries[0], facet: tags.tagMap.get(30), wall,
    })
    try {
      const cards = () => state.rows.value.flatMap(row => row.entries.map(entry =>
        [entry.tag.name, entry.count, entry.coverFiles.map(file => file.id)]))
      // 新建取值时墙的缓存还没更新。只列直接取值，不列「剧情」下的历史标签「文艺片」。
      tags.tags.push(chipTag(33, '动作', 30))
      assert.deepEqual(cards(), [['剧情', 1, [7]], ['动作', 0, []]])
      assert.equal(state.totalText.value, '2 种类型')
      // 整个维度都没有文件了，取值仍可查找和打开，旧拼图也随计数清空。
      wall.values = []
      assert.deepEqual(cards(), [['动作', 0, []], ['剧情', 0, []]])
      state.keyword.value = '剧情'
      assert.deepEqual(cards(), [['剧情', 0, []]])
      state.openValue(31)
      await flush()
      assert.equal(tab.library.valueId, 31)
    } finally { stop() }
  })

  await test('value cards: 3:4 covers that wait for thumbnails and fill each cell around the picture center', async () => {
    const { wallCoverFiles } = await server.ssrLoadModule('/src/utils/libraryDisplay.ts')
    const files = [{ id: 7, path: 'W/a.jpg', size: 10, modified_at: 1 }]
    assert.equal(wallCoverFiles({ tag_id: 1, count: 1, cover_file_ids: [7], cover_files: files }), files)
    // 旧缓存只有 id：仍按 id 取图（退避重试等缩略图生成）
    assert.deepEqual(wallCoverFiles({ tag_id: 1, count: 1, cover_file_ids: [7, 8] }), [
      { id: 7, path: '', size: 0 }, { id: 8, path: '', size: 0 },
    ])

    // 拼图交给 ThumbnailImage：缩略图生成后自动换上；原比例规格居中裁剪填满，不再用铺深色底的方形规格
    const markup = await renderMarkup('/src/components/library/CoverMosaic.vue', { files: [...files, { id: 8, path: 'W/b.jpg', size: 2 }] })
    assert.match(markup, /class="cover-mosaic n2"/)
    assert.equal((markup.match(/class="thumb-image"/g) ?? []).length, 2)
    assert.doesNotMatch(markup, /contain/)
    assert.match(markup, /\/api\/thumbnails\/7\?size=medium-fit/)
    assert.doesNotMatch(markup, /size=small/)
    // 指定了封面图：只显示它，填满
    const custom = await renderMarkup('/src/components/library/CoverMosaic.vue', { files, coverPath: 'D:/data/covers/x.jpg' })
    assert.match(custom, /class="cover-mosaic custom"/)
    assert.match(custom, /by-path\?path=D%3A%2Fdata%2Fcovers%2Fx\.jpg&(amp;)?size=large-fit/)
    assert.doesNotMatch(custom, /thumb-image/)

    const fs = await import('node:fs/promises')
    const read = path => fs.readFile(new URL(path, import.meta.url), 'utf8')
    const mosaic = await read('../src/components/library/CoverMosaic.vue')
    assert.match(mosaic, /aspect-ratio: 3 \/ 4;/)
    // 默认拼图以图片中心填满格子：不再留白
    assert.doesNotMatch(mosaic, /cover-mat|fit="contain"/)
    assert.match(await read('../src/components/ThumbnailImage.vue'), /object-fit: cover;\s*object-position: center;/)
    // 取值墙的行高按 3:4 的封面算；取值页头与取值墙都把带路径的文件交给拼图
    const wall = await read('../src/components/library/LibraryValueWall.vue')
    assert.match(wall, /\* 4 \/ 3\)/)
    assert.match(wall, /<CoverMosaic[^>]*:files="entry\.coverFiles"/)
    assert.match(await read('../src/components/library/LibraryValueHead.vue'), /<CoverMosaic[^>]*:files="coverFiles"/)
    // 三处入口都按各自的封面比例裁剪
    assert.match(await read('../src/components/library/LibraryMetaSection.vue'), /<CoverPickerDialog[^>]*:ratio="coverRatio"/)
    const head = await read('../src/components/library/LibraryValueHead.vue')
    assert.match(head, /<CoverPickerDialog[^>]*:ratio="coverRatio"/)
    assert.match(head, /isPerson\.value \? \[1, 1\] : \[3, 4\]/)
  })

  await test('cover picker pastes text into an input even when the clipboard also carries a bitmap', async () => {
    setup()
    const previous = libraryApi.uploadCover
    const uploads = []
    libraryApi.uploadCover = async blob => {
      uploads.push(blob)
      return { path: 'D:/data/covers/0123456789abcdef0123456789abcdef.png' }
    }
    const props = reactive({ modelValue: true, title: '更换封面', workspace: 'A', uploadable: true })
    const { state, emitted, stop } = await setupActions('/src/components/library/CoverPickerDialog.vue', props)
    try {
      const png = { type: 'image/png', size: 10 }
      let prevented = 0
      // 从 Excel 复制单元格：剪贴板里同时有文字和一张位图（WebView2 会多给一个图片条目）
      const paste = (target, text) => ({
        target,
        clipboardData: {
          files: [],
          items: [{ kind: 'string', type: 'text/plain', getAsFile: () => null }, { kind: 'file', type: 'image/png', getAsFile: () => png }],
          getData: format => (format === 'text/plain' ? text : ''),
        },
        preventDefault: () => { prevented += 1 },
      })
      const searchBox = { tagName: 'INPUT', type: 'text' }
      // 焦点在搜索框里：按文字粘贴，不拦截、不上传、不改封面
      state.handlePaste(paste(searchBox, '活着'))
      state.handlePaste(paste({ tagName: 'TEXTAREA' }, '活着'))
      state.handlePaste(paste({ tagName: 'DIV', isContentEditable: true }, '活着'))
      await flush()
      assert.deepEqual([prevented, uploads.length, emitted.filter(item => item[0] === 'pick').length], [0, 0, 0])
      assert.equal(state.pending.value, null)
      // 搜索框里粘贴的只有位图（截图）：照旧当作封面图拦下，先进预览
      state.handlePaste(paste(searchBox, ''))
      await flush()
      assert.deepEqual([prevented, uploads.length, !!state.pending.value], [1, 0, true])
      // 焦点不在输入框里：带文字也按图片处理，替换当前预览
      state.handlePaste(paste({ tagName: 'BUTTON' }, '活着'))
      await flush()
      assert.deepEqual([prevented, uploads.length, !!state.pending.value], [2, 0, true])
      // 确认后才上传并改封面
      await state.confirmPending()
      assert.equal(uploads.length, 1)
      assert.equal(emitted.filter(item => item[0] === 'pick').length, 1)
    } finally { stop(); libraryApi.uploadCover = previous }
  })

  await test('cover picker shows the upload entries only where uploads are allowed', async () => {
    const fs = await import('node:fs/promises')
    const read = path => fs.readFile(new URL(path, import.meta.url), 'utf8')
    // 上传条只在 uploadable 时出现
    const dialog = await read('../src/components/library/CoverPickerDialog.vue')
    assert.match(dialog, /<div v-if="uploadable" class="cover-upload-bar">/)
    // 只有「从本地选择图片…」一个按钮，旁边提示 Ctrl+V；不再写「或在工作区里选一张」
    assert.doesNotMatch(dialog, /从剪贴板粘贴|或在工作区里选一张|弹窗开着时也可以/)
    // 「重置」：resettable 时出现，不能重置时置灰，交给调用方处理 reset
    assert.match(dialog, /v-if="resettable"[\s\S]*?:disabled="uploading \|\| !canReset"[\s\S]*?@click="emit\('reset'\)"[\s\S]*?>重置\{\{ label \}\}</)
    // 粘贴的图先在弹窗里预览，确认后才设为封面；预览时选图区用 v-show 藏起来（目录位置与缩略图保留）
    assert.match(dialog, /<div\s+v-if="\(uploadable \|\| ratio\) && pending"[^>]*class="cover-paste-preview"/)
    // 给了比例时预览区换成裁剪组件
    assert.match(dialog, /<CoverCropper[\s\S]*?v-if="cropping && ratio && pending\.url"[\s\S]*?@confirm="confirmPending"/)
    assert.match(dialog, />设为\{\{ label \}\}</)
    assert.ok(dialog.includes('cropping ? `裁剪${label}` : `用这张图片做${label}？`'))
    assert.match(dialog, /\{ label: '封面', ratio: undefined \}/)
    // Enter 只在焦点停在预览容器本身时确认；焦点在「取消」等按钮上时交给按钮自己
    assert.match(dialog, /@keydown\.enter\.self\.prevent="confirmPending"/)
    // 取值页头（人物头像）把文案交给弹窗
    assert.match(await read('../src/components/library/LibraryValueHead.vue'), /<CoverPickerDialog[^>]*:label="coverLabel"/)
    assert.match(dialog, /<div v-show="!pending" class="cover-picker-body"[^>]*>/)
    assert.match(dialog, /:close-on-press-escape="!uploading && !pending"/)
    // 媒体信息区（文件封面）与取值页头（头像/封面）两处都开放上传
    for (const path of ['../src/components/library/LibraryMetaSection.vue', '../src/components/library/LibraryValueHead.vue']) {
      const source = await read(path)
      assert.match(source, /<CoverPickerDialog[^>]*\buploadable\b/)
      assert.match(source, /<CoverPickerDialog[^>]*\bresettable\b[^>]*:can-reset="[^"]+"[^>]*@reset="changeCover\(null\)"/)
    }
  })

  await test('DLG-19: workspace picker cells wait for their thumbnails instead of a bare img', async () => {
    const fs = await import('node:fs/promises')
    const picker = await fs.readFile(new URL('../src/components/WorkspaceFilePicker.vue', import.meta.url), 'utf8')
    // 格子交给 ThumbnailImage：透明占位保持等待、收到 thumbnail_ready 换地址、登记可见集，与文件网格共用规格
    assert.match(picker, /<ThumbnailImage[^>]*:file="entry"[^>]*:size="GRID_COVER_SIZE"/)
    assert.doesNotMatch(picker, /onImgError|thumbUrl\(|getThumbnailUrl/)
    // 缩略图的内容版本（大小与修改时间）不能在列表与搜索结果里丢掉
    assert.equal((picker.match(/modified_at: f\.modified_at/g) ?? []).length, 2)
    assert.match(picker, /size: e\.size/)
  })

  await test('library button reset lists only classes that some template still uses', async () => {
    const fs = await import('node:fs/promises')
    const root = new URL('../src/', import.meta.url)
    const css = await fs.readFile(new URL('styles/index.css', root), 'utf8')
    // 全局「媒体库原生按钮重置」的两条 :where(...) button 规则
    const lists = [...css.matchAll(/:where\(([^)]*)\) button:where\(:not\(\.el-button\)\)/g)].map(match => match[1])
    assert.equal(lists.length, 2)
    assert.equal(lists[0], lists[1])
    const classes = lists[0].split(',').map(item => item.trim().replace(/^\./, ''))
    // 已删除的「从文件名识别」弹窗不再留着类名
    assert.equal(classes.includes('library-guess-dialog'), false)
    assert.doesNotMatch(css, /library-guess-dialog/)
    // 每个类名都要有模板里的 class / popper-class 用到，删了组件就该一起删掉
    const files = (await fs.readdir(root, { recursive: true })).filter(name => name.endsWith('.vue'))
    const templates = await Promise.all(files.map(name => fs.readFile(new URL(name.replace(/\\/g, '/'), root), 'utf8')))
    for (const name of classes) {
      const used = new RegExp(`(?:^|\\s)(?:popper-)?class="(?:[^"]*\\s)?${name}(?:\\s[^"]*)?"`, 'm')
      assert.equal(templates.some(text => used.test(text)), true, name)
    }
  })

  await test('TASK-055: media cards in a facet-narrowed unsorted list say the facet was filled', async () => {
    const { tab } = setup({ unsorted: true, facetId: 10 })
    // SSR 输出里动态类与静态类的先后不固定：按类名集合找这一行
    const noteOf = markup => markup.match(/class="([^"]*\bmedia-note\b[^"]*)"[^>]*>([^<]*)</)
    const note = markup => noteOf(markup)?.[2] ?? null
    const base = { id: 9, name: '活着.mp4', path: 'A/movies/活着.mp4', size: 10, modified_at: 1, type: 'video' }
    const render = tagIds => renderMarkup('/src/components/library/MediaCard.vue', {
      selected: false, width: 160, variant: 'poster', file: { ...base, tag_ids: tagIds },
    })
    await withThumbnailEnv(async () => {
      // 还缺所看的导演：照旧列出缺的全部维度
      assert.equal(note(await render([31])), '还缺导演、演员')
      // 补上了导演、还缺演员：按导演看算整理好了
      assert.equal(note(await render([11])), '已补上导演')
      assert.deepEqual(noteOf(await render([11]))[1].split(' ').sort(), ['done', 'media-note'])
      // 全部缺失：缺任何一个都写出来
      tab.library = { ...tab.library, facetId: null }
      assert.equal(note(await render([11])), '还缺类型、演员')
      assert.equal(note(await render([11, 21, 31])), '已补全')
      // 不在未整理清单：没有这一行
      tab.library = { ...tab.library, unsorted: false }
      assert.equal(note(await render([11])), null)
    })
  })

  await test('card styles cover five cover ratios in dialog order with matching sizes', async () => {
    const {
      CARD_STYLE_SPECS, cardStyleSpec, mediaCardWidth, mediaCoverHeight, MEDIA_CARD_PADDING, libraryWording: wording,
    } = await server.ssrLoadModule('/src/utils/libraryDisplay.ts')
    // 设置弹窗里的顺序：2:3、16:9、3:4、4:3、1:1
    assert.deepEqual(CARD_STYLE_SPECS.map(spec => spec.ratioText), ['2:3', '16:9', '3:4', '4:3', '1:1'])
    assert.deepEqual(CARD_STYLE_SPECS.map(spec => spec.value), ['poster', 'frame', 'portrait', 'landscape', 'square'])
    // 封面高度按比例由封面宽度（卡片宽度减两侧内边距）算出
    const cover = 160 - MEDIA_CARD_PADDING * 2
    for (const spec of CARD_STYLE_SPECS) {
      const [w, h] = spec.ratio
      assert.equal(mediaCoverHeight(spec.value, 160), Math.round(cover * h / w), spec.ratioText)
    }
    // 2:3 用滑块原值；越横的封面卡片越宽
    assert.equal(mediaCardWidth('poster', 160), 160)
    assert.equal(mediaCardWidth('frame', 160), Math.round(160 * 1.55))
    const widths = ['poster', 'portrait', 'square', 'landscape', 'frame'].map(style => mediaCardWidth(style, 160))
    assert.deepEqual([...widths].sort((a, b) => a - b), widths)
    // 竖的封面按海报写信息行，其余按画面写
    assert.deepEqual(CARD_STYLE_SPECS.map(spec => spec.layout), ['poster', 'frame', 'poster', 'frame', 'frame'])
    // 不认识的样式按 2:3 海报处理
    assert.equal(cardStyleSpec('wall').value, 'poster')
    // 称呼先看收录类型，收视频时再看卡片样式：只有 2:3 海报说「部影片」
    assert.deepEqual(wording('poster', ['video']), { unit: '部', noun: '影片' })
    assert.deepEqual(wording('square', ['video', 'image']), { unit: '个', noun: '视频' })
    assert.deepEqual(wording('frame'), { unit: '个', noun: '视频' })
    assert.deepEqual(wording('poster', ['image']), { unit: '张', noun: '图片' })
    assert.deepEqual(wording('square', ['audio']), { unit: '首', noun: '音频' })
    assert.deepEqual(wording('landscape', ['image', 'audio']), { unit: '个', noun: '作品' })
  })

  await test('value picker ranks and labels values by the in-library count when one is given', async () => {
    const values = [
      { id: 1, name: '张三', parent_id: 9, file_count: 40 },
      { id: 2, name: '李四', parent_id: 9, file_count: 5 },
      { id: 3, name: '王五', parent_id: 9, file_count: 1 },
    ]
    const pick = (opts) => buildValueOptions(values, '', opts).options.map(option => [option.name, option.count])
    // 不给计数函数：照旧按标签自己的文件数
    assert.deepEqual(pick({}), [['张三', 40], ['李四', 5], ['王五', 1]])
    // 库内计数：张三在库里只有 2 个（其余是库没收录的类型或范围外的文件），排到后面
    const counts = { 2: 8, 3: 3 }
    assert.deepEqual(pick({ countOf: tag => counts[tag.id] ?? (tag.id === 1 ? 2 : 0) }), [['李四', 8], ['王五', 3], ['张三', 2]])
    // 计数还没取到：不显示数字，按名字排
    assert.deepEqual(pick({ countOf: () => null }).map(([, count]) => count), [null, null, null])
  })

  await test('UI-09-06: the mini cover names its source and resets only custom or frame-pinned covers', async () => {
    const { store, library } = setup()
    await store.search()
    const props = reactive({
      file: { ...store.files[0], path: 'A/movies/a.mp4', type: 'video', tag_ids: [31] },
      library: library.allLibraries[0],
      selectedCount: 1,
    })
    const { state, stop } = await setupActions('/src/components/library/LibraryMetaSection.vue', props)
    try {
      const look = () => [state.coverSourceText.value, state.canResetCover.value, state.hasOwnFrame.value]
      // 同目录的同名图片（自动找到，不算手动指定）
      props.file = { ...props.file, cover_path: 'A/movies/a.jpg', cover_custom: false, cover_mode: null }
      assert.deepEqual(look(), ['目录里的图片', false, true])
      assert.match(state.customCoverUrl.value, /by-path\?path=A%2Fmovies%2Fa\.jpg/)
      // 历史数据同时带着两项时，截图模式优先（与后端 resolve_media_covers 一致）
      props.file = { ...props.file, cover_path: 'A/movies/a.jpg', cover_custom: true, cover_mode: 'thumbnail' }
      assert.deepEqual(look(), ['视频画面', true, true])
      // 图片：画面就是自己
      props.file = { ...props.file, type: 'image', cover_path: null, cover_custom: false, cover_mode: null }
      assert.deepEqual(look(), ['图片本身', false, true])
      // 音频没有自身画面：找不到图片时没有封面
      props.file = { ...props.file, type: 'audio' }
      assert.deepEqual(look(), ['无', false, false])
      props.file = { ...props.file, cover_path: 'A/movies/x.png', cover_custom: true }
      assert.deepEqual(look(), ['自定义图片', true, false])
      // 小封面图按库的卡片比例：2:3 海报高 60，16:9 限宽 96
      props.library = { ...props.library, card_style: 'poster' }
      assert.deepEqual(state.miniCoverStyle.value, { width: '40px', height: '60px' })
    } finally { stop() }

    // 渲染：片名旁是小封面图（悬停写「更换」），没有封面行、下拉菜单与文件名识别；下方是照片墙
    const markup = await renderMarkup('/src/components/library/LibraryMetaSection.vue', {
      file: { ...store.files[0], path: 'A/movies/a.mp4', type: 'video', tag_ids: [31] },
      library: library.allLibraries[0],
      selectedCount: 1,
    })
    assert.match(markup, /class="mini-cover"[^>]*title="更换封面（当前：视频画面）"/)
    assert.match(markup, /class="mini-cover-mask"[^>]*>更换</)
    assert.doesNotMatch(markup, /cover-source|从文件名里认出|使用视频截图|视频截图（未找到同名图片）/)
    assert.doesNotMatch(markup, /<div class="mi-label plain"><span>封面</)
    assert.match(markup, /class="still-row"/)
    assert.match(markup, />照片墙</)
  })

  await test('UI-09-08: still names keep the file stem, a two-digit number and the image extension', async () => {
    const { imageExtension, stillSaveName } = await server.ssrLoadModule('/src/utils/imageSave.ts')
    assert.equal(stillSaveName('Inception.2010.1080p.mkv', 2, 'D:/data/stills/ab12.PNG'), 'Inception.2010.1080p-照片03.png')
    assert.equal(stillSaveName('活着.mp4', 0, 'C:\\data\\stills\\cd34.webp'), '活着-照片01.webp')
    assert.equal(stillSaveName('a.mp4', 11, 'D:/data/stills/ef56.jpg'), 'a-照片12.jpg')
    // Windows 文件名里不能出现的字符换成下划线；没有扩展名的图片不加点
    assert.equal(stillSaveName('a:b?.mkv', 0, 'D:/data/stills/noext'), 'a_b_-照片01')
    assert.deepEqual(['x/y.JPEG', 'y', 'dir.v1/file'].map(imageExtension), ['jpeg', '', ''])
  })

  await test('UI-09-08: the photo wall lists, adds through its dialog, previews pasted images and keeps duplicates out', async () => {
    const previous = { ...fileApi }
    const listed = [
      { id: 2, file_id: 1, path: 'D:/data/stills/bbbb.png', position: 1 },
      { id: 1, file_id: 1, path: 'D:/data/stills/aaaa.jpg', position: 0 },
    ]
    const uploads = []
    let served = { id: 3, file_id: 1, path: 'D:/data/stills/cccc.webp', position: 2 }
    fileApi.listStills = async id => { assert.equal(id, 1); return listed.map(item => ({ ...item })) }
    fileApi.uploadStill = async (id, blob) => { uploads.push([id, blob]); return { ...served } }
    const { state, stop } = await setupActions('/src/components/library/MediaStillStrip.vue', {
      fileId: 1, fileName: 'Inception.2010.mkv', coverPath: null,
    })
    try {
      // 挂载后读取，按 position 排序
      assert.equal(state.loaded.value, false)
      await state.loadStills()
      assert.deepEqual(state.stills.value.map(still => still.id), [1, 2])
      assert.match(state.thumbUrl(state.stills.value[0]), /by-path\?path=D%3A%2Fdata%2Fstills%2Faaaa\.jpg&size=medium-fit/)

      // 不是图片：就地说明，不发请求
      assert.equal(await state.addStill({ type: 'text/plain', size: 3 }), false)
      assert.equal(state.error.value, '只能添加图片')
      assert.equal(uploads.length, 0)

      // 「添加」打开添加照片弹窗；本地多选逐张上传，全部成功后弹窗关掉；
      // 同一张图重复上传时服务端给回已登记的那条，不重复追加
      state.openAdd()
      assert.equal(state.addOpen.value, true)
      const png = new Blob([new Uint8Array([1, 2, 3])], { type: 'image/png' })
      assert.equal(await state.uploadFiles([png, png]), 2)
      assert.deepEqual(state.stills.value.map(still => still.id), [1, 2, 3])
      assert.equal(uploads.length, 2)
      assert.deepEqual(messages.at(-1), ['success', '已添加 2 张照片'])
      assert.equal(state.addOpen.value, false)

      // 粘贴：先预览（本地 blob 地址），不上传
      let prevented = 0
      const pasteEvent = (target, files, text = '') => ({
        target, clipboardData: { files, items: [], getData: () => text }, preventDefault: () => { prevented++ },
      })
      served = { id: 4, file_id: 1, path: 'D:/data/stills/dddd.png', position: 3 }
      state.handlePaste(pasteEvent({ tagName: 'DIV' }, [png]))
      assert.equal(prevented, 1)
      // 在照片墙这一行上粘贴：打开添加照片弹窗，图片在弹窗里预览
      assert.equal(state.addOpen.value, true)
      assert.equal(state.pending.value.blob, png)
      assert.match(state.pending.value.url, /^blob:/)
      assert.equal(uploads.length, 2)
      // 焦点在输入框里、剪贴板又有文字：按文字粘贴，不拦截也不替换预览
      const staged = state.pending.value
      state.handlePaste(pasteEvent({ tagName: 'INPUT', type: 'text' }, [png], '一段文字'))
      assert.equal(prevented, 1); assert.equal(state.pending.value, staged)
      // 取消：回到原样，什么都没上传
      state.cancelPending()
      assert.equal(state.pending.value, null); assert.equal(uploads.length, 2)
      // 同一次粘贴已在这一行处理过、又冒泡到 document 上：不再处理
      state.handlePaste({ ...pasteEvent({ tagName: 'DIV' }, [png]), defaultPrevented: true })
      assert.equal(state.pending.value, null)
      // 再粘贴一次并确认：这才上传，预览随之清掉，弹窗关掉
      state.handlePaste(pasteEvent({ tagName: 'DIV' }, [png]))
      await state.confirmPending()
      assert.equal(uploads.length, 3); assert.equal(uploads.at(-1)[1], png)
      assert.equal(state.pending.value, null)
      assert.equal(state.addOpen.value, false)
      assert.deepEqual(state.stills.value.map(still => still.id), [1, 2, 3, 4])

      // 上传失败：预览留着，显示后端的原因，可以重试
      fileApi.uploadStill = async () => { throw { response: { status: 415, data: { detail: '不是能识别的图片' } } } }
      state.handlePaste(pasteEvent({ tagName: 'DIV' }, [png]))
      const previousError = console.error
      try { console.error = () => {}; await state.confirmPending() } finally { console.error = previousError }
      assert.notEqual(state.pending.value, null)
      assert.equal(state.error.value, '不是能识别的图片')
      assert.equal(state.addOpen.value, true)
      // 取消预览：上一张的错误提示一并清掉
      state.cancelPending()
      assert.equal(state.error.value, '')

      // 弹窗里点「粘贴图片」：剪贴板只有文字时说明一句
      const previousNavigator = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
      Object.defineProperty(globalThis, 'navigator', {
        configurable: true,
        value: { clipboard: { read: async () => [{ types: ['text/plain'], getType: async () => new Blob(['x']) }] } },
      })
      try {
        await state.pasteFromClipboard()
        assert.equal(state.error.value, '剪贴板里没有图片')
        assert.equal(state.pending.value, null)
      } finally {
        if (previousNavigator) Object.defineProperty(globalThis, 'navigator', previousNavigator)
        else delete globalThis.navigator
      }
    } finally { stop(); Object.assign(fileApi, previous) }
  })

  await test('DLG-21: the still viewer deletes after confirming, sets a cover and saves through the dialog', async () => {
    const previous = { ...fileApi }
    const previousConfirm = ElMessageBox.confirm
    const stills = [1, 2, 3].map(id => ({ id, file_id: 1, path: `D:/data/stills/s${id}.jpg`, position: id }))
    const deleted = []
    fileApi.listStills = async () => stills.map(item => ({ ...item }))
    fileApi.deleteStill = async (fileId, stillId) => { deleted.push([fileId, stillId]); return { success: true } }
    const { state, emitted, stop } = await setupActions('/src/components/library/MediaStillStrip.vue', {
      fileId: 1, fileName: 'Inception.2010.mkv', coverPath: 'D:/data/stills/s1.jpg',
    })
    try {
      await state.loadStills()
      // 原图走以 /preview 结尾的接口（img 可以用 ?session= 携带凭据）
      assert.deepEqual(
        state.viewerUrls.value.map(url => url.replace(/\?session=.*$/, '')),
        ['/api/files/1/stills/1/preview', '/api/files/1/stills/2/preview', '/api/files/1/stills/3/preview'],
      )
      state.openViewer(2)
      assert.deepEqual([state.viewerOpen.value, state.viewerIndex.value], [true, 2])

      // 设为封面：交给媒体信息区；已经是封面的那张不再发
      assert.equal(state.isCover(state.stills.value[0]), true)
      state.setCoverAt(0)
      assert.equal(emitted.length, 0)
      state.setCoverAt(1)
      assert.deepEqual(emitted, [['set-cover', 'D:/data/stills/s2.jpg']])

      // 删除先确认：取消时什么都不做
      let asked = ''
      ElMessageBox.confirm = async text => { asked = text; throw new Error('cancel') }
      await state.deleteAt(2)
      assert.match(asked, /删除照片 3/)
      assert.equal(deleted.length, 0)
      // 确认后删除，查看器停在原序号与最后一张中较小的那个，并重建
      ElMessageBox.confirm = async () => 'confirm'
      const key = state.viewerKey.value
      await state.deleteAt(2)
      assert.deepEqual(deleted, [[1, 3]])
      assert.deepEqual(state.stills.value.map(still => still.id), [1, 2])
      assert.deepEqual([state.viewerOpen.value, state.viewerIndex.value], [true, 1])
      assert.equal(state.viewerKey.value, key + 1)
      // 正在当封面的那张：确认语里说封面不受影响
      ElMessageBox.confirm = async text => { asked = text; return 'confirm' }
      await state.deleteAt(0)
      assert.match(asked, /封面不受影响/)
      await state.deleteAt(0)
      // 删空了：查看器关掉
      assert.deepEqual(state.stills.value, [])
      assert.equal(state.viewerOpen.value, false)

      // 保存到本地（Tauri）：系统保存对话框给出默认文件名，选好位置后由后端复制原图；取消时不发请求
      await state.loadStills()
      const saved = []
      fileApi.saveStillAs = async (fileId, stillId, target) => { saved.push([fileId, stillId, target]); return { path: target } }
      const dialogs = []
      let answer = 'D:/out/frame.jpg'
      globalThis.window = {
        __TAURI_INTERNALS__: { invoke: async (cmd, args) => { dialogs.push([cmd, args.options]); return answer } },
      }
      try {
        await state.saveAt(1)
        assert.equal(dialogs[0][0], 'plugin:dialog|save')
        assert.equal(dialogs[0][1].defaultPath, 'Inception.2010-照片02.jpg')
        assert.deepEqual(dialogs[0][1].filters, [{ name: '图片', extensions: ['jpg'] }])
        assert.deepEqual(saved, [[1, 2, 'D:/out/frame.jpg']])
        assert.deepEqual(messages.at(-1), ['success', '已保存到 D:/out/frame.jpg'])
        answer = null
        await state.saveAt(0)
        assert.equal(saved.length, 1)
      } finally { delete globalThis.window }
    } finally { stop(); Object.assign(fileApi, previous); ElMessageBox.confirm = previousConfirm }
  })

  await test('UI-09-08: the photo wall sits under the facet grid and listens to paste only on itself or its open dialog', async () => {
    const fs = await import('node:fs/promises')
    const read = path => fs.readFile(new URL(path, import.meta.url), 'utf8')
    const meta = await read('../src/components/library/LibraryMetaSection.vue')
    const strip = await read('../src/components/library/MediaStillStrip.vue')
    // 照片墙在 .mi-grid 之后，设为封面走媒体信息区的 changeCover
    assert.ok(meta.indexOf('<MediaStillStrip') > meta.indexOf('class="mi-grid"'))
    assert.match(meta, /<MediaStillStrip[^>]*@set-cover="changeCover"/)
    // 「更换封面」不再是下拉菜单：点小封面图直接打开 DLG-19
    assert.doesNotMatch(meta, /<el-dropdown/)
    assert.match(meta, /class="mini-cover"[\s\S]*?@click="coverPickerOpen = true"/)
    // 每张照片都可以直接「设为封面」，正在当封面的那张标「封面」
    assert.match(strip, /class="still-set-cover"[\s\S]*?@click="setCoverAt\(index\)"[\s\S]*?>设为封面</)
    assert.match(strip, /class="still-badge">封面</)
    // 「添加」打开添加照片弹窗：本地选择或粘贴；document 上的粘贴监听只在弹窗开着时挂上
    assert.match(strip, /class="still-add"[^>]*@click="openAdd"/)
    assert.match(strip, /<el-dialog[\s\S]*?v-model="addOpen"[\s\S]*?title="添加照片"/)
    assert.match(strip, /watch\(addOpen,[\s\S]*?if \(open\) document\.addEventListener\('paste', handlePaste\)/)
    // 大图查看器自定义工具栏；这一行上的粘贴同样进弹窗预览，复用「先预览再确认」
    assert.match(strip, /<el-image-viewer/)
    assert.match(strip, /#toolbar=/)
    assert.match(strip, /class="still-row"[\s\S]*?@paste="handlePaste"/)
    assert.match(strip, /usePastePreview\(\)/)
    assert.match(strip, />暂无照片</)
    assert.doesNotMatch(strip, />截图</)
    // 预览上的 Enter 只在焦点停在容器本身时确认；删除确认框开着时查看器不响应 Esc
    assert.match(strip, /@keydown\.enter\.self\.prevent="confirmPending"/)
    assert.match(strip, /:close-on-press-escape="!confirmingDelete"/)
  })

  await test('UI-08-11: the facet rail shows the selected tab shadow unclipped without growing the rail', async () => {
    const fs = await import('node:fs/promises')
    const rail = await fs.readFile(new URL('../src/components/library/LibraryFacetRail.vue', import.meta.url), 'utf8')
    const block = name => rail.match(new RegExp(`\\n\\.${name.replace(/\./g, '\\.')} \\{([^}]*)\\}`))?.[1] ?? ''
    // 属性名前不能是字母或连字符：padding 不能取到 scroll-padding
    const px = (css, prop) => (css.match(new RegExp(`(?<![\\w-])${prop}:\\s*([^;]+);`))?.[1] ?? '').trim().split(/\s+/).map(parseFloat)
    const tabs = block('rail-tabs')
    const pad = px(tabs, 'padding'), margin = px(tabs, 'margin')
    // 负外边距等量抵消内边距：维度条占位不变
    assert.equal(pad.length, 4); assert.deepEqual(margin, pad.map(value => -value))
    assert.match(tabs, /overflow-x: auto;/); assert.match(tabs, /overflow-y: hidden;/)
    // 裁剪框上下、左侧正好到维度条内缘
    const railPad = px(block('library-facet-rail'), 'padding')
    assert.deepEqual([pad[0], pad[2], pad[3]], [railPad[0], railPad[0], railPad[1]])
    // 键盘滚入视口的落点留出同样的左右内边距
    assert.deepEqual(px(tabs, 'scroll-padding'), [0, pad[1], 0, pad[3]])
    // 选中页签的阴影收在内边距里：向下 = y + blur，两侧 = blur
    const [, y, blur] = block('rail-item.on').match(/box-shadow: 0 (\d+)px (\d+)px /)
    assert.ok(Number(y) + Number(blur) <= pad[2])
    assert.ok(Number(blur) <= Math.min(pad[1], pad[3]))
  })

  console.log(JSON.stringify({ tests: results.length, results }))
} finally {
  await server.close()
}
