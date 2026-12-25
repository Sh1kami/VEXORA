<script>
  import { onMount, tick } from 'svelte'
  import Icon from './Icon.svelte'
  import HeroArt from './HeroArt.svelte'
  import Optics from './Optics.svelte'
  import GlassSurfaces from './GlassSurfaces.svelte'
  import CaptureImport from './CaptureImport.svelte'
  import TelegramSettings from './TelegramSettings.svelte'
  import ScreenMonitor from './ScreenMonitor.svelte'
  import Empty from './Empty.svelte'
  import Chart from './Chart.svelte'
  import { request, setToken, download, query, subscribeHostFx } from './api.js'
  import { label, money, number, numeric, percent, safeImage, time } from './format.js'

  const LOGO = './assets/vexora.svg'
  const navigation = [
    { id:'overview', text:'Главная', icon:'overview', short:'Главная', group:'Рабочая область' },
    { id:'catalog', text:'Каталог', icon:'catalog', short:'Каталог', group:'Рынок' },
    { id:'watchlist', text:'Избранное', icon:'star', short:'Избранное', group:'Рынок' },
    { id:'monitor', text:'Монитор экрана', icon:'radar', short:'Монитор', group:'Рынок' },
    { id:'opportunities', text:'Возможности', icon:'radar', short:'Сделки', group:'Рынок' },
    { id:'analytics', text:'Аналитика', icon:'analytics', short:'Аналитика', group:'Рынок' },
    { id:'paper', text:'Виртуальный перекуп', icon:'wallet', short:'Симулятор', group:'Лаборатория' },
    { id:'strategies', text:'Стратегии', icon:'layers', short:'Стратегии', group:'Лаборатория' },
    { id:'telegram', text:'Telegram', icon:'telegram', short:'Telegram', group:'Приложение' },
    { id:'settings', text:'Настройки', icon:'settings', short:'Настройки', group:'Приложение' },
  ]
  const simpleIds = ['overview','catalog','watchlist','opportunities','settings']
  const allIds = [...navigation.map((n) => n.id), 'notifications']
  const windows = { '24h':'24 ч', '7d':'7 дней', '14d':'14 дней', '30d':'30 дней', '90d':'90 дней' }
  const scenarioOptions = ['conservative','realistic','optimistic']
  const scenarioHelp = {
    conservative:'Дисконт к базовой цене, больший запас времени и меньшая вероятность исполнения.',
    realistic:'Базовый сценарий. Исчезновение объявления не считается продажей.',
    optimistic:'Меньшая задержка и более высокая оценка исполнения, не гарантия сделки.',
  }
  const readLocal = (key, fallback) => { try { return localStorage.getItem(key) ?? fallback } catch { return fallback } }
  const embedded = window.parent !== window
  const localCapture = ['localhost','127.0.0.1','[::1]','::1'].includes(location.hostname)
  const appearanceDefaults = {interface_mode:'simple',theme:'ice',optical:'standard',onboarding_completed:false,glass_opacity:55,glass_blur:65,glass_glow:true,visual_fx:true}
  const appearanceOptions = {interface_mode:['simple','advanced'],theme:['ice','lagoon','graphite','violet'],optical:['standard','minimal']}
  const legacyKeys = {interface_mode:'vexora.mode',theme:'vexora.theme',optical:'vexora.optical',onboarding_completed:'vexora.onboarding'}
  let preferencesLoaded = $state(false)
  let onboardingCompleted = $state(false)
  let hydrationPromise = null
  let preferenceQueue = Promise.resolve()
  function validAppearance(key, value) {
    if (key === 'onboarding_completed' || key === 'glass_glow' || key === 'visual_fx') return typeof value === 'boolean'
    if (key === 'glass_opacity') return Number.isInteger(value) && value >= 30 && value <= 90
    if (key === 'glass_blur') return Number.isInteger(value) && value >= 0 && value <= 100
    return appearanceOptions[key]?.includes(value)
  }
  function normalizeAppearance(value) {
    return Object.fromEntries(Object.entries(appearanceDefaults).map(([key,fallback]) => [key,validAppearance(key,value?.[key]) ? value[key] : fallback]))
  }
  function applyAppearance(value) {
    const next = normalizeAppearance(value)
    mode=next.interface_mode; theme=next.theme; optical=next.optical; onboardingCompleted=next.onboarding_completed
    glassOpacity=next.glass_opacity; glassBlur=next.glass_blur; glassGlow=next.glass_glow; visualFX=next.visual_fx
  }
  async function hydrateAppearance(saved) {
    if (!hydrationPromise) hydrationPromise = (async () => {
      let next = normalizeAppearance(saved)
      if (!embedded && saved?.ui_preferences_migrated === false) {
        const changes = {}; let hasLegacy = false
        for (const [key,cacheKey] of Object.entries(legacyKeys)) {
          const raw = readLocal(cacheKey,null)
          const value = key === 'onboarding_completed' ? (raw === '1' ? true : null) : raw
          if (!validAppearance(key,value)) continue
          hasLegacy = true
          // Explicit non-default durable preferences win over stale browser values.
          if (next[key] === appearanceDefaults[key] && value !== next[key]) changes[key] = value
        }
        if (hasLegacy) {
          try { next = normalizeAppearance(await request('/settings','PATCH',{...changes,ui_preferences_migrated:true})) }
          catch { showToast('Не удалось перенести прежние настройки. Сохранённые данные не изменены.') }
        }
      }
      applyAppearance(next); preferencesLoaded=true
    })()
    await hydrationPromise
  }
  // Serial writes preserve ordering on rapid palette/mode switches. Never save secrets.
  function persistPreferences(values) {
    const task = preferenceQueue.then(() => request('/settings','PATCH',{...values,ui_preferences_migrated:true}))
    preferenceQueue = task.catch(() => {})
    return task
  }
  async function rememberAppearance(changes) {
    if (connection !== 'ready' || !preferencesLoaded) { showToast('Настройка изменена только для текущего окна. Ядро недоступно.'); return }
    try { await persistPreferences(changes) }
    catch { showToast('Настройка изменена только для текущего окна. Сохранение не удалось.') }
  }
  const routeFromHash = () => { const id = location.hash.slice(1); return allIds.includes(id) ? id : 'overview' }
  let route = $state(routeFromHash())
  let mode = $state(appearanceDefaults.interface_mode)
  let theme = $state(appearanceDefaults.theme)
  let optical = $state(appearanceDefaults.optical)
  let glassOpacity = $state(appearanceDefaults.glass_opacity)
  let glassBlur = $state(appearanceDefaults.glass_blur)
  let glassGlow = $state(appearanceDefaults.glass_glow)
  let visualFX = $state(appearanceDefaults.visual_fx)
  let hostVisualFX = $state(null)
  const effectiveFX = $derived(visualFX && hostVisualFX!==false)
  let server = $state('Phoenix')
  let status = $state(null)
  let connection = $state('loading')
  let menu = $state(false)
  let catalog = $state([])
  let watchlist = $state([])
  let opportunities = $state([])
  let notifications = $state([])
  let portfolios = $state([])
  let portfolio = $state(null)
  let strategies = $state([])
  let diagnostics = $state(null)
  let settings = $state(null)
  let native = $state(null)
  let analytics = $state(null)
  let comparison = $state(null)
  let analyticsItem = $state('')
  let comparisonItem = $state('')
  let comparisonServer = $state('')
  let compareMode = $state(false)
  let period = $state('30d')
  let chartKind = $state('sales')
  let q = $state('')
  let category = $state('')
  let opportunitySort = $state('detected_at')
  let showIgnored = $state(false)
  let listSort = $state('name')
  let loading = $state(false)
  let error = $state('')
  let actionError = $state('')
  let busy = $state(false)
  let toast = $state('')
  let toastTimer, pollHandle
  let routeEpoch = 0
  let modal = $state('')
  let dialog = $state(null)
  let form = $state({})
  let modalItem = $state(null)
  let portfolioId = $state('')
  let importKind = $state('catalog')
  let importText = $state('')
  let importError = $state('')
  let importFilename = $state('')
  let importResult = $state(null)
  let authToken = $state('')
  let onboardingServer = $state('Phoenix')
  let sellLot = $state(null)
  let listingReview = $state(null)
  let paperReport = $state(null)
  let reportDays = $state(7)
  let autoStrategy = $state('')
  let autoEnabled = $state(false)
  let modeledOutcome = $state(null)
  let confirmedReset = $state(false)
  let settingsDraft = $state({})
  let telegramSettings = $state(null)

  const demo = $derived(status?.mode === 'demo')
  const categories = $derived([...new Set(catalog.map((i) => i.category).filter(Boolean))].sort((a,b)=>a.localeCompare(b,'ru')))
  const watchIds = $derived(new Set(watchlist.map((i) => i.item_id)))
  const activeOpportunities = $derived(opportunities.filter((i) => i.status !== 'ignored'))
  const opportunitiesShown = $derived([...opportunities].filter((i) => showIgnored || i.status !== 'ignored').sort((a,b) => {
    if (opportunitySort === 'detected_at') return String(b.detected_at ?? '').localeCompare(String(a.detected_at ?? ''))
    return Number(b[opportunitySort] ?? -Infinity) - Number(a[opportunitySort] ?? -Infinity)
  }))
  const shownCatalog = $derived(catalog.filter((i) => (!category || i.category === category) && (!q.trim() || [i.name,i.item_id,i.category].some((t) => String(t ?? '').toLocaleLowerCase('ru').includes(q.trim().toLocaleLowerCase('ru'))))).sort((a,b)=>String(a[listSort] ?? '').localeCompare(String(b[listSort] ?? ''),'ru',{numeric:true})))
  const unread = $derived(notifications.filter((n) => !isRead(n)).length)
  const connectionLabel = $derived(connection === 'ready' ? (demo ? 'Демо-сессия' : 'Ядро подключено') : connection === 'loading' ? 'Подключение' : connection === 'auth' ? 'Требуется вход' : 'Ядро недоступно')
  const title = $derived(navigation.find((i)=>i.id === route)?.text ?? 'Уведомления')
  const activeStats = $derived(analytics?.stats?.periods?.[period] ?? {})
  let summaryPnl = $state(null)
  let availableServers = $state([])
  const servers = $derived([...new Set(['Phoenix', server, ...availableServers.map((s) => typeof s === 'string' ? s : s.name).filter(Boolean)])])
  const liveEnabled = $derived(status?.sources?.live === true || status?.sources?.live === 'connected')
  const isSimple = $derived(mode !== 'advanced')

  function isRead(n) { return !!(n.read ?? n.is_read ?? n.read_at) }
  function showToast(message) {
    toast = message
    clearTimeout(toastTimer)
    toastTimer = setTimeout(() => toast = '', 4000)
  }
  function goto(id) {
    menu = false
    if (route === id) { void loadView(); return }
    location.hash = id
  }
  function switchRoute() {
    route = routeFromHash()
    menu = false; error = ''; q = ''; category = ''
    window.scrollTo({ top: 0 })
    void loadView()
  }
  async function changePalette(value) { if (!validAppearance('theme',value)) return; theme = value; await rememberAppearance({theme:value}) }
  async function changeOptical(value) { if (!validAppearance('optical',value)) return; optical = value; await rememberAppearance({optical:value}) }
  async function saveGlass(key, value) {
    if (!validAppearance(key,value)) return
    if (key === 'glass_opacity') glassOpacity=value
    else if (key === 'glass_blur') glassBlur=value
    else if (key === 'glass_glow') glassGlow=value
    else if (key === 'visual_fx') visualFX=value
    await rememberAppearance({[key]:value})
  }
  async function resetGlass() {
    glassOpacity=appearanceDefaults.glass_opacity
    glassBlur=appearanceDefaults.glass_blur
    glassGlow=appearanceDefaults.glass_glow
    await rememberAppearance({glass_opacity:glassOpacity,glass_blur:glassBlur,glass_glow:glassGlow})
  }
  async function changeMode(value, save = true) {
    if (!validAppearance('interface_mode',value)) return
    mode = value
    if (value === 'simple' && ['analytics','paper','strategies'].includes(route)) goto('overview')
    if (save) await rememberAppearance({interface_mode:value})
  }
  function flagError(err) {
    if (err.status === 401 || err.status === 403) { connection = 'auth'; status = null }
    return err.name === 'TimeoutError' ? 'Ядро не ответило вовремя. Попробуйте ещё раз.' : err.message === 'Failed to fetch' ? 'Нет связи с ядром VEXORA.' : err.message
  }
  async function getStatus() {
    try {
      status = await request('/status')
      await hydrateAppearance(status.settings)
      connection = 'ready'
      if (status.server && server !== status.server) { server = status.server; analytics = null }
      return true
    } catch (err) {
      if (err.status === 401 || err.status === 403) { connection = 'auth'; if (!modal) await openDialog('auth') }
      else connection = 'offline'
      status = null
      return false
    }
  }
  const onServer = (path, params = {}) => path + query({ server, ...params })
  async function loadView() {
    const id = ++routeEpoch
    loading = true; error = ''
    if (!(await getStatus())) { if (id === routeEpoch) loading = false; return }
    if (id !== routeEpoch) return
    const visible = route
    try {
      const calls = {
        overview: { opportunities: onServer('/opportunities'), portfolios: '/portfolios' },
        catalog: { catalog: onServer('/catalog'), watchlist: onServer('/watchlist') },
        watchlist: { watchlist: onServer('/watchlist'), strategies: '/strategies' },
        opportunities: { opportunities: onServer('/opportunities'), portfolios: '/portfolios' },
        analytics: { catalog: onServer('/catalog') },
        paper: { portfolios: '/portfolios', catalog: onServer('/catalog'), strategies: '/strategies' },
        strategies: { strategies: '/strategies' },
        settings: { settings: '/settings', diagnostics: '/diagnostics', servers: '/servers' },
        telegram: { watchlist: onServer('/watchlist'), strategies: '/strategies', ...(localCapture?{telegramSettings:'/telegram'}:{}) },
        notifications: { notifications: '/notifications' },
      }[visible] ?? {}
      if (!calls.notifications) calls.notifications = '/notifications'
      const results = Object.fromEntries(await Promise.all(Object.entries(calls).map(async ([key,path])=>[key,await request(path)])))
      if (id !== routeEpoch) return
      if (results.catalog) catalog = results.catalog
      if (results.watchlist) watchlist = results.watchlist
      if (results.opportunities) opportunities = results.opportunities
      if (results.portfolios) {
        portfolios = results.portfolios
        if (visible === 'overview') {
          const reports = await Promise.all(portfolios.map((p) => request('/portfolios/' + encodeURIComponent(p.id)).catch(() => null)))
          if (id !== routeEpoch) return
          summaryPnl = reports.length && reports.every((p)=>p && numeric(p.realized_profit)) ? reports.reduce((total,p)=>total + p.realized_profit,0) : null
        }
      }
      if (results.notifications) notifications = results.notifications
      if (results.telegramSettings) telegramSettings = results.telegramSettings
      if (results.strategies) strategies = results.strategies
      if (results.settings) { settings = results.settings; settingsDraft = { ...settings } }
      if (results.servers) availableServers = Array.isArray(results.servers) ? results.servers : results.servers.servers ?? []
      if (results.diagnostics) diagnostics = results.diagnostics
      if (visible === 'analytics') {
        if (!catalog.some((item) => item.item_id === analyticsItem)) analyticsItem = catalog[0]?.item_id ?? ''
        if (analyticsItem) await loadAnalytics(analyticsItem, id)
        else analytics = null
      }
      if (visible === 'paper') {
        if (!portfolios.some((p) => String(p.id) === String(portfolioId))) portfolioId = portfolios[0]?.id ?? ''
        if (portfolioId !== '') await loadPortfolio(portfolioId, id)
        else portfolio = null
      }
    } catch (err) { if (id === routeEpoch) error = flagError(err) }
    finally {
      if (id === routeEpoch) {
        loading = false
        if (connection === 'ready' && preferencesLoaded && !onboardingCompleted && !modal) void openDialog('onboard')
      }
    }
  }
  async function loadAnalytics(itemId, epoch = routeEpoch) {
    analyticsItem = itemId
    if (!itemId) { analytics = null; return }
    const result = await request(onServer('/analytics/' + encodeURIComponent(itemId)))
    if (epoch === routeEpoch && analyticsItem === itemId) {
      analytics = result
      chartKind = result.sales?.length ? 'sales' : result.aggregates?.length ? 'aggregates' : result.listings?.length ? 'listings' : 'sales'
    }
  }
  async function loadComparison() {
    comparison = null
    const selected = comparisonItem || analyticsItem
    if (!selected || !compareMode) return
    try {
      comparison = await request('/analytics/' + encodeURIComponent(selected) + query({ server: comparisonServer.trim() || server }))
    } catch (err) { showToast(flagError(err)) }
  }
  async function loadPortfolio(id, epoch = routeEpoch) {
    portfolioId = id
    const result = await request('/portfolios/' + encodeURIComponent(id))
    if (epoch === routeEpoch && String(id) === String(portfolioId)) {
      portfolio = result
      autoStrategy = result.automation?.strategy_id ?? result.strategy_id ?? ''
      autoEnabled = !!(result.automation?.enabled ?? result.auto_enabled)
      await loadPaperReport(id, reportDays)
    }
  }
  async function loadPaperReport(id, days) {
    reportDays = days
    const result = await request('/portfolios/' + encodeURIComponent(id) + '/report' + query({days}))
    if (String(id) === String(portfolioId) && days === reportDays) paperReport = result
  }
  async function saveAutomation() {
    await act(async () => {
      if (!autoStrategy) throw new Error('Выберите стратегию для симуляции.')
      await request('/portfolios/' + encodeURIComponent(portfolioId) + '/automation','PUT',{strategy_id:autoStrategy,enabled:autoEnabled})
      showToast('Виртуальная автоматизация сохранена')
      await loadPortfolio(portfolioId)
    })
  }
  async function modelResale() {
    await act(async () => {
      modeledOutcome = await request('/portfolios/' + encodeURIComponent(portfolioId) + '/holdings/' + encodeURIComponent(sellLot.id) + '/simulate-resale' + query({quantity:Number(form.quantity)}),'POST')
      if (modeledOutcome?.side === 'sell' || modeledOutcome?.filled || modeledOutcome?.trade) await loadPortfolio(portfolioId)
    })
  }
  async function reviewListing() {
    return act(async () => {
      listingReview = await request('/opportunities/' + encodeURIComponent(modalItem.id) + '/listing')
    })
  }
  async function pauseResume() {
    await act(async () => {
      await request('/settings','PATCH',{monitor_enabled:!status?.monitor?.enabled})
      showToast(status?.monitor?.enabled ? 'Мониторинг приостановлен' : 'Мониторинг включён')
      await loadView()
    })
  }
  async function act(action) {
    if (busy) return
    busy = true; actionError = ''
    try { await action() } catch (err) {
      actionError = flagError(err)
      if (!modal) showToast(actionError)
    } finally { busy = false }
  }
  async function openDialog(name, item = null) {
    modal = name; modalItem = item; actionError = ''; form = {}; listingReview = null; modeledOutcome = null
    if (name === 'onboard') onboardingServer = server
    if (name === 'watch') form = item ? { enabled:item.enabled ?? true, target_price:item.target_price ?? '', min_profit:item.min_profit ?? '', min_discount_pct:item.min_discount_pct ?? '', strategy_id:item.strategy_id ?? '' } : { enabled:true }
    if (name === 'newPortfolio') form = { name:'', balance:1000000, scenario:'realistic', fee_bps:status?.settings?.fee_bps ?? '' }
    if (name === 'buy') form = { item_id:item?.item_id ?? catalog[0]?.item_id ?? '', price:item?.price ?? '', quantity:1, portfolio_id:portfolioId || portfolios[0]?.id || '' }
    if (name === 'sell') { sellLot = item; form = {price:'', quantity:1} }
    if (name === 'strategy') {
      const options = item?.rules ?? item?.settings ?? {}
      form = { name:item?.name ? (item.builtin || item.preset ? item.name + ' · копия' : item.name) : '', ...options,
        max_price:options.max_purchase_price, max_stat_age_hours:options.max_history_age_hours }
    }
    if (name === 'reset') confirmedReset = false
    if (name === 'import') { importError = ''; importText = ''; importResult = null; importFilename = '' }
    await tick()
    if (!dialog?.open) dialog?.showModal()
  }
  function closeDialog() {
    dialog?.close()
    modal = ''; modalItem = null; actionError = ''; authToken = ''
  }
  async function finishOnboarding(skip = false) {
    await act(async () => {
      const choices = {onboarding_completed:true,interface_mode:mode,theme,optical,glass_opacity:glassOpacity,glass_blur:glassBlur,glass_glow:glassGlow,visual_fx:visualFX}
      if (!skip) {
        const selected=onboardingServer.trim()
        if (!selected) throw new Error('Укажите сервер.')
        choices.server=selected
      }
      const saved = await persistPreferences(choices)
      if (saved?.onboarding_completed !== true) throw new Error('Не удалось подтвердить завершение настройки.')
      applyAppearance(saved)
      if (saved.server) server=saved.server
      closeDialog(); await loadView()
    })
  }
  async function approveAuth() {
    setToken(authToken); authToken = ''
    if (await getStatus()) { closeDialog(); await loadView() }
    else actionError = 'Доступ не подтверждён. Проверьте токен.'
  }
  function numberOrNull(v) { return v === '' || v === undefined || v === null ? null : Number(v) }
  async function toggleFavorite(item) {
    await act(async () => {
      const remove = watchIds.has(item.item_id)
      const path = onServer('/watchlist/' + encodeURIComponent(item.item_id))
      await request(path, remove ? 'DELETE' : 'PUT', remove ? undefined : {enabled:true})
      watchlist = await request(onServer('/watchlist'))
      showToast(remove ? 'Убрано из избранного' : 'Добавлено в избранное')
    })
  }
  async function saveWatch() {
    await act(async () => {
      const { enabled, strategy_id } = form
      await request(onServer('/watchlist/' + encodeURIComponent(modalItem.item_id)), 'PUT', {
        enabled:!!enabled, target_price:numberOrNull(form.target_price),
        min_profit:numberOrNull(form.min_profit), min_discount_pct:numberOrNull(form.min_discount_pct),
        strategy_id:strategy_id === '' || strategy_id == null ? null : strategy_id,
      })
      closeDialog(); showToast('Настройки сохранены'); await loadView()
    })
  }
  async function toggleWatch(item) {
    await act(async () => {
      const { target_price,min_profit,min_discount_pct,strategy_id } = item
      await request(onServer('/watchlist/' + encodeURIComponent(item.item_id)), 'PUT',
        { enabled:!item.enabled,target_price,min_profit,min_discount_pct,strategy_id })
      await loadView()
    })
  }
  async function hideOpportunity(row) {
    await act(async () => {
      await request('/opportunities/' + encodeURIComponent(row.id), 'PATCH', {status:row.status === 'ignored' ? 'active' : 'ignored'})
      closeDialog(); await loadView()
    })
  }
  async function markRead(n) {
    await act(async () => {
      await request('/notifications/' + encodeURIComponent(n.id), 'PATCH', {read:true})
      notifications = await request('/notifications')
    })
  }
  async function createPortfolio() {
    await act(async () => {
      const result = await request('/portfolios','POST',{name:form.name.trim(),balance:Number(form.balance),scenario:form.scenario,fee_bps:numberOrNull(form.fee_bps)})
      portfolioId = result.id
      closeDialog(); showToast('Виртуальный портфель создан')
      if (route !== 'paper') goto('paper'); else await loadView()
    })
  }
  async function buy() {
    await act(async () => {
      if (!form.portfolio_id) throw new Error('Сначала создайте виртуальный портфель.')
      await request('/portfolios/' + encodeURIComponent(form.portfolio_id) + '/buy','POST',{
        item_id:form.item_id, server:modalItem?.server ?? server, price:Number(form.price), quantity:Number(form.quantity),
        ...(modalItem?.id && modalItem?.listing_id ? { opportunity_id:modalItem.id } : {}),
      })
      closeDialog(); showToast('Виртуальная покупка записана'); await loadView()
    })
  }
  async function sell() {
    await act(async () => {
      await request('/portfolios/' + encodeURIComponent(portfolioId) + '/sell','POST',{lot_id:sellLot.id ?? sellLot.lot_id, price:Number(form.price), quantity:Number(form.quantity)})
      closeDialog(); showToast('Виртуальная продажа записана'); await loadView()
    })
  }
  async function resetPortfolio() {
    if (!confirmedReset) return
    await act(async () => {
      await request('/portfolios/' + encodeURIComponent(portfolioId) + '/reset','POST',{})
      closeDialog(); showToast('Портфель сброшен'); await loadView()
    })
  }
  async function saveStrategy() {
    await act(async () => {
      const body = {
        name:form.name.trim(), min_discount_pct:numberOrNull(form.min_discount_pct), min_net_profit:numberOrNull(form.min_net_profit),
        min_roi_pct:numberOrNull(form.min_roi_pct), max_purchase_price:numberOrNull(form.max_price),
        min_sales:numberOrNull(form.min_sales), max_history_age_hours:numberOrNull(form.max_stat_age_hours),
        min_liquidity:numberOrNull(form.min_liquidity), target_price:numberOrNull(form.target_price),
        min_confidence:numberOrNull(form.min_confidence), categories:String(form.categories ?? '').split(',').map((x)=>x.trim()).filter(Boolean),
        excluded_items:String(form.excluded_items ?? '').split(',').map((x)=>x.trim()).filter(Boolean),
      }
      const exists = modalItem && !(modalItem.builtin || modalItem.preset)
      const {name, ...rules} = body
      await request('/strategies' + (exists ? '/' + encodeURIComponent(modalItem.id) : ''),exists ? 'PATCH' : 'POST',{name,rules})
      closeDialog(); showToast('Стратегия сохранена'); await loadView()
    })
  }
  async function deleteStrategy() {
    await act(async () => {
      await request('/strategies/' + encodeURIComponent(modalItem.id),'DELETE')
      closeDialog(); showToast('Стратегия удалена'); await loadView()
    })
  }
  async function saveSettings() {
    await act(async () => {
      const body = {
        server:String(settingsDraft.server).trim(), monitor_enabled:!!settingsDraft.monitor_enabled,
        poll_seconds:Number(settingsDraft.poll_seconds), fee_bps:numberOrNull(settingsDraft.fee_bps),
        theme, optical, interface_mode:mode, glass_opacity:glassOpacity, glass_blur:glassBlur, glass_glow:glassGlow, visual_fx:visualFX,
      }
      await persistPreferences(body); showToast('Настройки сохранены'); await loadView()
    })
  }
  async function importFile(event) {
    const file = event.currentTarget.files?.[0]
    if (!file) return
    if (file.size > 5 * 1024 * 1024) { importError = 'Размер файла ограничен 5 МБ.'; return }
    importFilename = file.name; importText = (await file.text()).replace(/^\uFEFF/,''); importError = ''
  }
  async function importRows() {
    importError = ''
    try {
      const content = importText.trim()
      if (!content) throw new Error('Добавьте файл или вставьте данные.')
      let payload
      if (content.startsWith('[') || content.startsWith('{')) {
        const parsed = JSON.parse(content)
        const records = Array.isArray(parsed) ? parsed : parsed.records
        if (!Array.isArray(records)) throw new Error('Укажите JSON-массив записей.')
        payload = {kind:importKind,records}
      } else payload = {kind:importKind,csv:content}
      await act(async () => { importResult = await request('/import','POST',payload); showToast('Данные импортированы'); await loadView() })
    } catch (err) { importError = err.message }
  }
  async function saveFile(kind) {
    await act(async () => {
      await download('/' + kind, kind === 'backup' ? 'vexora-backup.sqlite3' : 'vexora-export.json')
      showToast(kind === 'backup' ? 'Резервная копия готова' : 'Экспорт готов')
    })
  }
  async function nativeRefresh() {
    if (!window.pywebview?.api?.desktop_status) return
    try { native = await window.pywebview.api.desktop_status() } catch { native = null }
  }
  async function nativeSet(key, next) {
    await act(async () => {
      const nextState = await window.pywebview.api.desktop_preference(key, next)
      if (nextState.error) throw new Error(nextState.error)
      native = nextState
    })
  }
  async function startAnalytics(item) {
    analyticsItem = item.item_id
    if (mode !== 'advanced') await changeMode('advanced')
    goto('analytics')
  }
  async function pollStatus() {
    if (document.visibilityState !== 'visible' || busy) return
    if (await getStatus()) {
      try {
        notifications = await request('/notifications')
      } catch { /* Status remains available */ }
      if (route === 'overview' || route === 'opportunities') {
        try { opportunities = await request(onServer('/opportunities')) } catch { /* keep last values */ }
      }
    }
  }
  function activeRows(result) {
    const list = chartKind === 'listings' ? result?.listings : chartKind === 'aggregates' ? result?.aggregates : result?.sales
    const now = demo ? Math.max(Date.now(), ...(list ?? []).map((x) => Date.parse(x.sold_at ?? x.observed_at ?? x.date ?? x.day ?? x.period_start)).filter(Number.isFinite)) : Date.now()
    const days = {'24h':1,'7d':7,'14d':14,'30d':30,'90d':90}[period] ?? 30
    return (list ?? []).filter((x)=>{ const t=Date.parse(x.sold_at ?? x.observed_at ?? x.date ?? x.day ?? x.period_start); return Number.isFinite(t) && t >= now-days*86400000 && t <= now+300000 })
  }
  const reducedMotion=matchMedia('(prefers-reduced-motion: reduce)')
  const forcedColors=matchMedia('(forced-colors: active)')
  let glowFrame=0, lastGlow=null, glowTarget=null, glowX=0, glowY=0
  function clearGloss() {
    if (glowFrame) cancelAnimationFrame(glowFrame)
    glowFrame=0; glowTarget=null
    if (lastGlow) {
      lastGlow.style.removeProperty('--cursor-x'); lastGlow.style.removeProperty('--cursor-y')
      lastGlow=null
    }
  }
  function changeGloss(event) {
    if (optical === 'minimal' || !effectiveFX || !glassGlow || document.hidden || event.pointerType === 'touch' || reducedMotion.matches || forcedColors.matches) {
      clearGloss(); return
    }
    glowTarget=event.target instanceof Element ? event.target.closest('.hero,.panel,.signal-bar,.bottom-dock') : null
    glowX=event.clientX; glowY=event.clientY
    if (glowFrame) return
    glowFrame=requestAnimationFrame(()=>{
      glowFrame=0
      if (lastGlow && lastGlow!==glowTarget) {
        lastGlow.style.removeProperty('--cursor-x'); lastGlow.style.removeProperty('--cursor-y')
      }
      lastGlow=glowTarget
      if (!lastGlow?.isConnected) return
      const r=lastGlow.getBoundingClientRect()
      if (!r.width || !r.height) return
      lastGlow.style.setProperty('--cursor-x',Math.max(0,Math.min(100,100*(glowX-r.left)/r.width)).toFixed(1)+'%')
      lastGlow.style.setProperty('--cursor-y',Math.max(0,Math.min(100,100*(glowY-r.top)/r.height)).toFixed(1)+'%')
    })
  }
  let fxPulse=$state(null), pulseTimer=0, pulseSerial=0
  function clearPulse(){clearTimeout(pulseTimer);pulseTimer=0;fxPulse=null}
  function clearDecorations(){clearGloss();clearPulse()}
  function playRipple(event){
    if(!effectiveFX||document.hidden||reducedMotion.matches||forcedColors.matches||event.detail===0)return
    const control=event.target instanceof Element?event.target.closest('button.button,button.nav-item,.bottom-dock button,.segmented button,button.icon-button'):null
    if(!control||control.disabled||control.closest('dialog[open]'))return
    clearPulse()
    fxPulse={x:event.clientX,y:event.clientY,id:++pulseSerial}
    pulseTimer=setTimeout(clearPulse,590)
  }
  // A single one-shot light ring; no background animation/loop. The cursor
  // effect is also cleared as soon as the master switch or OS preference changes.
  $effect(()=>{if(!effectiveFX)clearDecorations();else if(!glassGlow||optical==='minimal')clearGloss()})
  function onVisibility(){if(document.hidden)clearDecorations()}
  function onMotion(){if(reducedMotion.matches||forcedColors.matches)clearDecorations()}
  onMount(() => {
    const shell=document.querySelector('.app-shell')
    const unsubscribeHost=subscribeHostFx(value=>{hostVisualFX=value})
    shell?.addEventListener('pointermove',changeGloss,{passive:true})
    shell?.addEventListener('pointerleave',clearGloss)
    shell?.addEventListener('click',playRipple,{passive:true})
    document.addEventListener('visibilitychange',onVisibility)
    reducedMotion.addEventListener('change',onMotion)
    forcedColors.addEventListener('change',onMotion)
    window.addEventListener('hashchange',switchRoute)
    window.addEventListener('pywebviewready',nativeRefresh)
    void nativeRefresh()
    void loadView()
    pollHandle = setInterval(pollStatus, 20000)
    return () => {
      unsubscribeHost()
      shell?.removeEventListener('pointermove',changeGloss)
      shell?.removeEventListener('pointerleave',clearGloss)
      shell?.removeEventListener('click',playRipple)
      document.removeEventListener('visibilitychange',onVisibility)
      reducedMotion.removeEventListener('change',onMotion)
      forcedColors.removeEventListener('change',onMotion)
      window.removeEventListener('hashchange',switchRoute)
      window.removeEventListener('pywebviewready',nativeRefresh)
      clearInterval(pollHandle); clearTimeout(toastTimer); clearDecorations()
    }
  })
</script>

<Optics/>
<div class="app-shell" class:simple={isSimple} data-theme={theme} data-optical={optical} data-glow={glassGlow ? 'on' : 'off'} data-fx={effectiveFX?'on':'off'} data-local-fx={visualFX?'on':'off'}
     data-glass-opacity={glassOpacity} data-glass-blur={glassBlur} style:--glass-alpha={glassOpacity/100}
     style:--liquid-blur={glassBlur*.18+'px'}>
  <GlassSurfaces {optical} {theme} opacity={glassOpacity} blur={glassBlur}/>
  {#if fxPulse && effectiveFX}{#key fxPulse.id}<span class="fx-ripple" aria-hidden="true" style:left={fxPulse.x+'px'} style:top={fxPulse.y+'px'}></span>{/key}{/if}
  <a class="skip-link" href="#main" onclick={(e)=>{e.preventDefault();document.getElementById("main")?.focus()}}>Перейти к содержимому</a>
  <header class="topbar">
    <button class="brand" onclick={() => goto('overview')} aria-label="VEXORA — главная">
      <img src={LOGO} alt="" width="36" height="36"/>
      <span class="brand-title">VEXORA<span>MARKET INTELLIGENCE</span></span>
    </button>
    <div class="header-center">
      <span class="session-chip"><span class="status-dot" class:online={connection==='ready'}></span>{connectionLabel}</span>
    </div>
    <div class="header-actions">
      <div class="segmented mode-selector" aria-label="Режим интерфейса">
        <button class:chosen={isSimple} aria-pressed={isSimple} onclick={() => changeMode('simple')}>Простой</button>
        <button class:chosen={!isSimple} aria-pressed={!isSimple} onclick={() => changeMode('advanced')}>Расширенный</button>
      </div>
      <button class="icon-button bell-button" aria-label={'Уведомления' + (unread ? ', непрочитанных ' + unread : '')} title="Уведомления" onclick={() => goto('notifications')}><Icon name="bell"/>{#if unread}<span class="bell-count">{unread > 9 ? '9+' : unread}</span>{/if}</button>
      {#if !isSimple}<button class="icon-button mobile-menu" aria-label="Меню" aria-expanded={menu} onclick={() => menu = !menu}><Icon name="menu"/></button>{/if}
    </div>
  </header>

  {#if !isSimple}
    <aside class="sidebar" class:open={menu} aria-label="Расширенная навигация">
      <button class="workspace-tag" onclick={() => goto("settings")} aria-label="Изменить сервер в настройках"><span class="workspace-icon"><Icon name="server" size={18}/></span><span class="workspace-info"><b>{server}</b><span>Сервер рынка</span></span><Icon name="down" size={15}/></button>
      <nav aria-label="Разделы">
        {#each [...new Set(navigation.map(n=>n.group))] as group}
          <p class="nav-section">{group}</p>
          {#each navigation.filter((n)=>n.group===group) as n}
            <button class="nav-item" class:selected={route === n.id} aria-current={route === n.id ? 'page' : undefined} onclick={() => goto(n.id)}><Icon name={n.icon} size={18}/><span>{n.text}</span>{#if route===n.id}<i></i>{/if}</button>
          {/each}
        {/each}
      </nav>
      <div class="sidebar-footer"><Icon name="shield" size={16}/><span>Только аналитика</span><span class="version">v{status?.version ?? '0.1.0'}</span></div>
    </aside>
  {/if}

  <main id="main" class="page" data-route={route} tabindex="-1">
    {#if demo}
      <div class="notice demo-notice"><Icon name="layers" size={17}/><p><b>Демо-режим.</b> Примеры помечены как демонстрационные и отделены от ваших данных.</p></div>
    {/if}
    {#if connection === 'offline' || connection === 'auth'}
      <div class="notice warning-notice"><Icon name="alert" size={19}/><p>{connection === 'auth' ? 'Для работы с этим сервером нужен токен доступа.' : 'Не удалось подключиться к ядру VEXORA. Данные сейчас недоступны.'}</p><button class="button tertiary" onclick={connection === 'auth' ? () => openDialog('auth') : loadView}>{connection === 'auth' ? 'Войти' : 'Повторить'}</button></div>
    {/if}
    {#if error}<div class="notice warning-notice" role="alert"><Icon name="alert"/><p>{error}</p><button class="button tertiary" onclick={loadView}>Повторить</button></div>{/if}

    {#if route === 'overview'}
      <section class="hero glass" aria-labelledby="hero-title">
        <div class="hero-material"><HeroArt/></div>
        <div class="hero-content">
          <div class="eyebrow"><span class="tiny-line"></span> РЫНОЧНЫЙ ТЕРМИНАЛ <span class="eyebrow-server">/ {server.toUpperCase()}</span></div>
          <h1 id="hero-title">Рынок <span>в фокусе.</span></h1>
          <p>Отслеживай нужные товары, сравнивай реальные продажи и проверяй идеи без риска для игрового баланса.</p>
          <div class="hero-actions"><button class="button primary" onclick={() => goto('catalog')}><Icon name="catalog" size={18}/> Открыть каталог <Icon name="arrow" size={17}/></button><button class="button secondary translucent" onclick={() => goto('watchlist')}><Icon name="star" size={18}/> Избранное</button></div>
        </div>
        <div class="hero-stamp" aria-hidden="true"><span>V / X</span><i></i><span>01</span></div>
      </section>

      <section class="signal-bar" aria-label="Ключевые показатели">
        <div class="signal"><Icon name="star"/><div><span>В избранном</span><strong>{number(status?.counts?.watchlist)}</strong></div></div>
        <div class="signal"><Icon name="radar"/><div><span>Возможности</span><strong>{number(status?.counts?.opportunities)}</strong></div></div>
        {#if !isSimple}<div class="signal"><Icon name="analytics"/><div><span>Потенциальная прибыль</span><strong>{activeOpportunities.some((o) => numeric(o.net_profit)) ? money(activeOpportunities.reduce((sum,o) => sum + Number(o.net_profit ?? 0),0)) : '—'}</strong></div></div>{/if}
        <div class="signal"><Icon name="bell"/><div><span>Уведомления</span><strong>{number(status?.counts?.notifications)}</strong></div></div>
        {#if !isSimple}<div class="signal"><Icon name="wallet"/><div><span>Результат симуляции</span><strong>{money(summaryPnl)}</strong></div></div>{/if}
      </section>

      <div class="dashboard-grid">
        <section class="panel opportunities-panel">
          <div class="panel-head"><div><div class="eyebrow">СИГНАЛЫ</div><h2>Последние возможности</h2></div><button class="icon-button" aria-label="Все возможности" title="Все возможности" onclick={() => goto('opportunities')}><Icon name="arrow"/></button></div>
          {#if activeOpportunities.length}
            <div class="compact-list">
              {#each activeOpportunities.slice(0,4) as row (row.id)}
                <button class="compact-row" onclick={() => openDialog('opportunity',row)}><span class="item-symbol"><Icon name="radar" size={18}/></span><span class="compact-copy"><b>{row.name ?? row.item_id}</b><small>{label(row.kind)} · {time(row.detected_at)}</small></span><span class="compact-end"><b>{money(row.price)}</b><small class="positive">{numeric(row.net_profit) ? '+' + money(row.net_profit) : '—'}</small></span><Icon name="chevron" size={16}/></button>
              {/each}
            </div>
          {:else}
            <Empty icon="radar" title={loading ? 'Проверяем сигналы' : 'Пока тихо'} description={loading ? 'Загружаем сохранённые возможности.' : 'Выгодные предложения появятся здесь, когда будут данные по товарам из избранного.'} action={loading ? '' : 'К избранному'} onclick={() => goto('watchlist')}/>
          {/if}
        </section>
        <section class="panel sources-panel">
          <div class="panel-head"><div><div class="eyebrow">ПОДКЛЮЧЕНИЯ</div><h2>Источники</h2></div><button class="icon-button" aria-label="Настройки источников" title="Настройки источников" onclick={() => goto('settings')}><Icon name="settings"/></button></div>
          <div class="source-list">
            <div class="source-row"><span class="source-icon"><Icon name="database" size={18}/></span><div><b>Каталог и продажи</b><span>{demo ? 'Демонстрационные записи' : 'Ручной импорт'}</span></div><span class="status-dot" class:online={connection==='ready'}></span></div>
            <div class="source-row"><span class="source-icon"><Icon name="pulse" size={18}/></span><div><b>Live-объявления</b><span>{demo ? 'Демо · не реальный рынок' : liveEnabled ? 'Подключены' : 'Не подключены'}</span></div><span class="status-dot" class:online={!demo && liveEnabled}></span></div>
            {#if localCapture&&!demo}<div class="source-row"><span class="source-icon"><Icon name="radar" size={18}/></span><div><b>Монитор экрана</b><span>Локально · запуск вручную</span></div><button class="icon-button" aria-label="Настройка монитора экрана" title="Настройка монитора экрана" onclick={()=>goto('monitor')}><Icon name="chevron" size={16}/></button></div>{/if}
            <div class="source-row"><span class="source-icon"><Icon name="telegram" size={18}/></span><div><b>Telegram</b><span>{status?.telegram?.external?'Внешний сервис':status?.telegram?.enabled?'Уведомления включены':status?.telegram?.configured?'Чат привязан':'Личный бот не настроен'}</span></div><button class="icon-button" aria-label="Настройка Telegram" title="Настройка Telegram" onclick={()=>goto('telegram')}><Icon name="chevron" size={16}/></button></div>
          </div>
          {#if !isSimple}<div class="panel-spacer"></div><button class="button tertiary source-action" onclick={() => openDialog('import')}><Icon name="upload" size={16}/> Импортировать данные</button>{/if}
        </section>
      </div>
    {:else}
      <div class="page-title">
        <div><div class="eyebrow"><span class="tiny-line"></span> {server.toUpperCase()} <span class="eyebrow-server">/ VEXORA</span></div><h1>{title}</h1>
          <p>{({
            catalog:'Найди товар по названию, категории или игровому ID.',
            watchlist:'Только выбранные товары участвуют в мониторинге.',
            opportunities:'Сигналы на основе доступных объявлений и подтверждённой истории.',
            analytics:'Подтверждённые сделки, периоды и ликвидность.',
            paper:'Виртуальный баланс и сделки. Реальные действия в игре не выполняются.',
            strategies:'Правила отбора сигналов и сценарии оценки.',
            settings:'Источники, интерфейс и локальные данные.',
            telegram:'Личный бот для уведомлений о подходящих рыночных наблюдениях.',
            monitor:'Локальное распознавание видимых цен в выбранной области рынка, только после ручного запуска.',
            notifications:'События, сохранённые в центре уведомлений VEXORA.',
          })[route]}</p>
        </div>
        <div class="page-title-actions">
          {#if route === 'catalog'}{#if localCapture&&!demo}<button class="button secondary" onclick={() => openDialog('capture')}><Icon name="upload" size={17}/> Снимок рынка</button><button class="button secondary" onclick={()=>goto('monitor')}><Icon name="radar" size={17}/> Монитор экрана</button>{/if}<button class="button secondary" onclick={() => openDialog('import')}><Icon name="upload" size={17}/> Импорт</button>{/if}
          {#if route === 'paper'}<button class="button primary" onclick={() => openDialog('newPortfolio')}><Icon name="plus" size={17}/> Портфель</button>{/if}
          {#if route === 'strategies'}<button class="button primary" onclick={() => openDialog('strategy')}><Icon name="plus" size={17}/> Стратегия</button>{/if}
          {#if route === 'watchlist'}<button class="button primary" onclick={() => goto('catalog')}><Icon name="plus" size={17}/> Добавить товар</button>{/if}
          <button class="icon-button" aria-label="Обновить" title="Обновить" onclick={loadView} disabled={loading}><Icon name="refresh" size={18}/></button>
        </div>
      </div>
      {#if route === 'catalog'}
        <section class="panel content-panel">
          <div class="toolbar">
            <label class="search-field"><Icon name="search" size={19}/><input type="search" placeholder="Название или ID товара" aria-label="Найти товар" bind:value={q}/></label>
            <label class="inline-choice"><span class="sr-only">Категория</span><select bind:value={category}><option value="">Все категории</option>{#each categories as cat}<option value={cat}>{cat}</option>{/each}</select></label>
            <label class="inline-choice"><span class="sr-only">Сортировка каталога</span><select bind:value={listSort}><option value="name">По названию</option><option value="item_id">По ID</option></select></label>
            <span class="toolbar-total">{shownCatalog.length} из {catalog.length}</span>
          </div>
          {#if shownCatalog.length}
            <div class="table-wrap"><table><thead><tr><th>Товар</th><th>Категория</th><th>ID</th><th>Вариант</th><th class="align-right">Действия</th></tr></thead>
              <tbody>{#each shownCatalog as item (item.server + ':' + item.item_id)}
                <tr><td>{#snippet itemRow(item)}<span class="table-item"><span class="item-symbol">{#if safeImage(item.image_url)}<img src={safeImage(item.image_url)} alt="" loading="lazy" referrerpolicy="no-referrer"/>{:else}<Icon name="layers" size={19}/>{/if}</span><b>{item.name || item.item_id}</b></span>{/snippet}{@render itemRow(item)}</td><td>{item.category || '—'}</td><td class="mono">{item.item_id}</td><td>{item.variant || 'Базовый'}</td>
                <td><div class="table-actions">{#if !isSimple}<button class="icon-button" title="Аналитика" aria-label={'Аналитика: '+item.name} onclick={() => startAnalytics(item)}><Icon name="analytics" size={17}/></button>{/if}<button class="icon-button favorite-button" class:favorited={watchIds.has(item.item_id)} title={watchIds.has(item.item_id) ? 'Убрать из избранного' : 'В избранное'} aria-label={(watchIds.has(item.item_id) ? 'Убрать из избранного: ' : 'В избранное: ')+item.name} aria-pressed={watchIds.has(item.item_id)} disabled={busy} onclick={() => toggleFavorite(item)}><Icon name="star" size={17}/></button></div></td></tr>
              {/each}</tbody></table></div>
          {:else}
            <Empty icon="catalog" title={loading ? 'Загружаем каталог' : catalog.length ? 'Ничего не найдено' : 'Каталог пока пуст'} description={catalog.length ? 'Попробуйте другой запрос или уберите фильтр категории.' : 'Добавьте товары из подтверждённого источника через импорт. Приложение не создаёт тестовые товары в рабочем режиме.'} action={!loading && !catalog.length ? 'Импортировать каталог' : ''} onclick={() => { importKind='catalog'; void openDialog('import') }}/>
          {/if}
        </section>
      {:else if route === 'watchlist'}
        <section class="panel content-panel">
          {#if watchlist.length}
            <div class="table-wrap"><table><thead><tr><th>Товар</th><th>Целевая цена</th><th>Мин. прибыль</th><th>Мин. скидка</th><th>Мониторинг</th><th class="align-right">Действия</th></tr></thead>
              <tbody>{#each watchlist as item (item.item_id)}
                <tr><td><span class="table-item"><span class="item-symbol"><Icon name="star" size={18}/></span><span><b>{item.name || item.item_id}</b><small>{item.category ?? item.item_id}</small></span></span></td><td>{money(item.target_price)}</td><td>{money(item.min_profit)}</td><td>{percent(item.min_discount_pct)}</td>
                <td><button class="toggle" class:checked={item.enabled} role="switch" aria-label={'Мониторинг: '+item.name} aria-checked={!!item.enabled} disabled={busy} onclick={() => toggleWatch(item)}><i></i></button></td>
                <td><div class="table-actions"><button class="icon-button" aria-label={'Настроить: '+item.name} title="Настроить" onclick={() => openDialog('watch',item)}><Icon name="edit" size={17}/></button><button class="icon-button" aria-label={'Убрать: '+item.name} title="Убрать из избранного" onclick={() => toggleFavorite(item)} disabled={busy}><Icon name="trash" size={17}/></button></div></td></tr>
              {/each}</tbody></table></div>
          {:else}
            <Empty icon="star" title={loading ? 'Загружаем избранное' : 'Ничего не отслеживается'} description="Нажмите звёздочку рядом с товаром в каталоге, чтобы задать цену и критерии уведомлений." action="Открыть каталог" onclick={() => goto('catalog')}/>
          {/if}
        </section>
      {:else if route === 'opportunities'}
        <section class="panel content-panel">
          <div class="toolbar"><label class="inline-choice">Сортировка <select bind:value={opportunitySort}><option value="detected_at">Сначала новые</option><option value="net_profit">По чистой прибыли</option><option value="discount_pct">По скидке</option><option value="confidence">По достоверности</option></select></label><label class="checkbox auto-end"><input type="checkbox" bind:checked={showIgnored}/> Включить скрытые</label></div>
          {#if opportunitiesShown.length}
            <div class="table-wrap"><table><thead><tr><th>Товар и событие</th><th>Цена</th><th>Медиана</th><th>Скидка</th><th>Чистая прибыль</th><th>Достоверность</th><th class="align-right">Подробнее</th></tr></thead>
              <tbody>{#each opportunitiesShown as row (row.id)}
                <tr class:muted-row={row.status==='ignored'}><td><span class="table-item"><span class="item-symbol"><Icon name="radar" size={18}/></span><span><b>{row.name || row.item_id}</b><small>{label(row.kind)} · {time(row.detected_at)}</small></span></span></td><td>{money(row.price)}</td><td>{money(row.market_price)}</td><td>{percent(row.discount_pct)}</td><td class:positive={Number(row.net_profit)>0}>{money(row.net_profit)}</td><td>{percent(row.confidence)}</td><td><div class="table-actions"><button class="icon-button" title="Подробнее" aria-label={'Подробнее: '+(row.name||row.item_id)} onclick={() => openDialog('opportunity',row)}><Icon name="chevron" size={18}/></button></div></td></tr>
              {/each}</tbody></table></div>
          {:else}
            <Empty icon="radar" title={loading ? 'Загружаем сигналы' : 'Нет подходящих предложений'} description={demo ? 'Проверьте критерии избранного или импортируйте демонстрационные объявления.' : 'Без разрешённого live-источника новые сигналы возможны только после ручного импорта объявлений.'} action="К избранному" onclick={() => goto('watchlist')}/>
          {/if}
        </section>
      {:else if route === 'analytics'}
        <section class="panel content-panel">
          <div class="toolbar analytics-toolbar">
            <label class="inline-choice">Товар<select value={analyticsItem} onchange={(e) => loadAnalytics(e.currentTarget.value).catch((err)=>showToast(flagError(err)))}><option value="">Выберите товар</option>{#each catalog as item}<option value={item.item_id}>{item.name}</option>{/each}</select></label>
            <label class="checkbox"><input type="checkbox" bind:checked={compareMode} onchange={loadComparison}/> Сравнение</label>
            <div class="segmented period-selector" aria-label="Период">{#each Object.entries(windows) as [value,name]}<button class:chosen={period===value} aria-pressed={period===value} onclick={() => period=value}>{name}</button>{/each}</div>
          </div>
          {#if compareMode}
            <div class="toolbar compare-toolbar"><label class="inline-choice">Товар для сравнения<select bind:value={comparisonItem} onchange={loadComparison}><option value="">Тот же товар</option>{#each catalog as item}<option value={item.item_id}>{item.name}</option>{/each}</select></label><label class="inline-choice">Сервер<input placeholder={server} bind:value={comparisonServer} onkeydown={(e)=>{if(e.key==='Enter')void loadComparison()}}/></label><button class="button secondary" onclick={loadComparison}>Сравнить</button></div>
          {/if}
          {#if analytics}
            <div class="analytics-summary">
              <div><span>Медиана сделок</span><b>{money(activeStats.median)}</b></div><div><span>Средняя цена</span><b>{money(activeStats.mean)}</b></div><div><span>Продаж</span><b>{number(activeStats.sales_count)}</b></div><div><span>Объём торгов</span><b>{money(activeStats.volume)}</b></div><div><span>Достоверность</span><b>{percent(analytics.stats?.confidence)}</b></div>
            </div>
            <div class="chart-head"><h2>История цен</h2><div class="segmented"><button class:chosen={chartKind==='sales'} aria-pressed={chartKind==='sales'} onclick={() => chartKind='sales'}>Сделки</button><button class:chosen={chartKind==='aggregates'} aria-pressed={chartKind==='aggregates'} onclick={() => chartKind='aggregates'}>Агрегаты</button><button class:chosen={chartKind==='listings'} aria-pressed={chartKind==='listings'} onclick={() => chartKind='listings'}>Наблюдения</button></div></div>
            <Chart rows={activeRows(analytics)} comparison={compareMode ? activeRows(comparison) : []} name={analytics.item?.name} otherName={comparison ? [comparison.item?.name,comparison.item?.server].filter(Boolean).join(' · ') : ''} grouped={chartKind==='aggregates'} observed={chartKind==='listings'}/>
            {#if chartKind === 'aggregates'}<div class="line-note"><Icon name="info" size={16}/> Дневные агрегаты показаны отдельно и не подменяют медиану отдельных сделок.</div>{/if}
            {#if chartKind==='listings'}
              <div class="line-note"><Icon name="shield" size={16}/> История виденных цен — не подтверждённые продажи и не доказательство доступности объявления. Точки не соединяются в ряд цен одной сделки.</div>
              <div class="analytics-details">
                <div><span>Наблюдений за период</span><b>{number(activeRows(analytics).length)}</b></div>
                <div><span>Минимум наблюдений</span><b>{activeRows(analytics).length ? money(Math.min(...activeRows(analytics).map(r=>r.price))) : '—'}</b></div>
                <div><span>Максимум наблюдений</span><b>{activeRows(analytics).length ? money(Math.max(...activeRows(analytics).map(r=>r.price))) : '—'}</b></div>
              </div>
              {#if activeRows(analytics).length}<div class="table-wrap"><table><thead><tr><th>Время наблюдения</th><th>Цена за единицу</th><th>Количество</th><th>Источник</th></tr></thead><tbody>{#each activeRows(analytics) as row}<tr><td>{time(row.observed_at)}</td><td>{money(row.price)}</td><td>{row.quote_basis==='visible_unit_ask'?'Не считано':number(row.quantity)}</td><td>{row.quote_basis==='visible_unit_ask'?'Экран · цена за 1 шт.':row.source==='manual:screenshot-ocr'?'Ручной снимок · OCR':row.source==='manual:ocr-text'?'Ручной текст':row.source}</td></tr>{/each}</tbody></table></div>{/if}
              <div class="line-note">Показано до 100 последних наблюдений. История продаж рассчитывается отдельно.</div>
            {:else}
            <div class="analytics-details">
              <div><span>Диапазон</span><b>{money(activeStats.min)} / {money(activeStats.max)}</b></div><div><span>Продаж в день</span><b>{number(activeStats.rate_per_day)}</b></div><div><span>Консервативная оценка</span><b>{money(analytics.stats?.conservative_price)}</b></div><div><span>Последняя продажа</span><b>{time(analytics.stats?.most_recent_sale_at)}</b></div>
            </div>
            {/if}
          {:else}
            <Empty icon="analytics" title="Выберите товар" description="Графики строятся только по доступным данным. Импортируйте историю, если её ещё нет." action="Импортировать продажи" onclick={() => {importKind='sales'; void openDialog('import')}}/>
          {/if}
        </section>
      {:else if route === 'paper'}
        {#if portfolios.length && portfolio}
          <section class="panel content-panel">
            <div class="toolbar"><label class="inline-choice">Портфель<select value={portfolioId} onchange={(e)=>loadPortfolio(e.currentTarget.value).catch((err)=>showToast(flagError(err)))}>{#each portfolios as p}<option value={p.id}>{p.name}</option>{/each}</select></label><span class="badge quiet">{label(portfolio.scenario)}</span><button class="button primary auto-end" onclick={() => openDialog('buy')}><Icon name="plus" size={17}/> Виртуальная покупка</button></div>
            <div class="analytics-summary">
              <div><span>Доступно</span><b>{money(portfolio.balance)}</b></div><div><span>Начальный баланс</span><b>{money(portfolio.initial_balance)}</b></div><div><span>Реализованный результат</span><b class:positive={Number(portfolio.realized_profit)>0}>{money(portfolio.realized_profit)}</b></div><div><span>Позиций на складе</span><b>{number(portfolio.holdings?.length ?? 0)}</b></div>
            </div>
            <div class="line-note"><Icon name="shield" size={17}/> {scenarioHelp[portfolio.scenario] ?? 'Симуляция не взаимодействует с игровой валютой.'}</div>
          </section>
          <div class="paper-grid">
            <section class="panel content-panel"><div class="panel-head"><div><div class="eyebrow">АКТИВЫ</div><h2>Виртуальный склад</h2></div></div>
              {#if portfolio.holdings?.length}
                <div class="table-wrap"><table><thead><tr><th>Товар</th><th>Кол-во</th><th>Закупка</th><th class="align-right">Действия</th></tr></thead><tbody>{#each portfolio.holdings as lot}
                  <tr><td><b>{lot.name ?? catalog.find((i)=>i.item_id===lot.item_id)?.name ?? lot.item_id}</b></td><td>{number(lot.quantity ?? lot.remaining_quantity)}</td><td>{money(lot.unit_cost ?? lot.price ?? lot.buy_price)}</td><td><div class="table-actions"><button class="button tertiary" onclick={() => openDialog('sell',lot)}>Продать</button></div></td></tr>
                {/each}</tbody></table></div>
              {:else}<Empty icon="layers" title="Склад пуст" description="Виртуальные покупки добавят позиции в этот портфель."/>{/if}
            </section>
            <section class="panel content-panel"><div class="panel-head"><div><div class="eyebrow">ОТЧЁТ</div><h2>История операций</h2></div><button class="icon-button" aria-label="Экспорт" title="Экспорт" onclick={() => saveFile('export')}><Icon name="download" size={17}/></button></div>
              {#if portfolio.history?.length}<div class="table-wrap"><table><thead><tr><th>Операция</th><th>Сумма</th><th>Время</th></tr></thead><tbody>{#each portfolio.history as item}
                <tr><td><b>{label(item.side ?? item.kind ?? item.action)}</b><small>{item.item_id ?? ''}</small></td><td>{money(item.cash_delta ?? item.gross ?? item.price)}</td><td>{time(item.created_at ?? item.occurred_at)}</td></tr>
              {/each}</tbody></table></div>
              {:else}<Empty icon="clock" title="Операций ещё нет" description="Покупки, продажи и результаты симуляции будут видны здесь."/>{/if}
            </section>
          </div>
          <section class="panel content-panel report-panel">
            <div class="panel-head"><div><div class="eyebrow">ВИРТУАЛЬНЫЙ РЕЗУЛЬТАТ</div><h2>Отчёт по портфелю</h2></div><div class="segmented" aria-label="Период отчёта"><button class:chosen={reportDays===1} aria-pressed={reportDays===1} onclick={() => loadPaperReport(portfolioId,1).catch((err)=>showToast(flagError(err)))}>За день</button><button class:chosen={reportDays===7} aria-pressed={reportDays===7} onclick={() => loadPaperReport(portfolioId,7).catch((err)=>showToast(flagError(err)))}>За неделю</button></div></div>
            {#if paperReport}<div class="analytics-summary"><div><span>Виртуальных покупок</span><b>{number(paperReport.purchases)}</b></div><div><span>Виртуальных продаж</span><b>{number(paperReport.sales)}</b></div><div><span>Чистый результат</span><b>{money(paperReport.realized_profit)}</b></div><div><span>Доходность</span><b>{percent(paperReport.return_pct)}</b></div></div>{/if}
            {#if paperReport?.strategies?.length}
              <div class="table-wrap"><table><thead><tr><th>Стратегия</th><th>Покупок</th><th>Продаж</th><th>Результат</th><th>Доходность</th></tr></thead><tbody>
              {#each paperReport.strategies as row}<tr><td><b>{strategies.find((s)=>s.id===row.strategy_id)?.name ?? (row.strategy_id || 'Ручные сделки')}</b></td><td>{number(row.purchases)}</td><td>{number(row.sales)}</td><td>{money(row.pnl)}</td><td>{percent(row.return_pct)}</td></tr>{/each}</tbody></table></div>
            {/if}
          </section>
          <section class="panel content-panel">
            <div class="panel-head"><div><div class="eyebrow">СЦЕНАРИИ</div><h2>Виртуальная автоматизация</h2></div></div>
            <div class="toolbar"><label class="inline-choice">Стратегия <select bind:value={autoStrategy}><option value="">Выберите стратегию</option>{#each strategies as s}<option value={s.id}>{s.name}</option>{/each}</select></label><label class="checkbox"><input type="checkbox" bind:checked={autoEnabled}/> Покупать виртуально</label><button class="button secondary" disabled={busy || !autoStrategy} onclick={saveAutomation}>Сохранить правило</button></div>
            <div class="line-note"><Icon name="shield" size={17}/> Никогда не выполняет покупок в игре. Ручные снимки объявлений не запускают автосимуляцию.</div>
          </section>
          <button class="button tertiary danger reset-action" onclick={() => openDialog('reset')}><Icon name="trash" size={17}/> Сбросить этот портфель</button>
        {:else}
          <section class="panel content-panel"><Empty icon="wallet" title={loading ? 'Загружаем портфели' : 'Начни с первого портфеля'} description="Дай стратегии виртуальный стартовый капитал и сравни её результаты без риска." action="Создать портфель" onclick={() => openDialog('newPortfolio')}/></section>
        {/if}
      {:else if route === 'strategies'}
        <section class="panel content-panel">
          {#if strategies.length}
            <div class="table-wrap"><table><thead><tr><th>Стратегия</th><th>Мин. скидка</th><th>Мин. прибыль</th><th>Мин. продаж</th><th class="align-right">Действия</th></tr></thead><tbody>
              {#each strategies as s (s.id)}
                {@const rules=s.rules ?? s.settings ?? s}
                <tr><td><span class="table-item"><span class="item-symbol"><Icon name="layers" size={18}/></span><span><b>{s.name}</b><small>{(s.builtin || s.preset) ? 'Готовая стратегия' : 'Пользовательская'}</small></span></span></td><td>{percent(rules.min_discount_pct)}</td><td>{money(rules.min_net_profit ?? rules.min_profit)}</td><td>{number(rules.min_sales)}</td><td><div class="table-actions"><button class="icon-button" title={(s.builtin || s.preset) ? 'Создать на основе' : 'Изменить'} aria-label={((s.builtin || s.preset) ? 'Создать на основе: ' : 'Изменить: ') + s.name} onclick={() => openDialog('strategy',s)}><Icon name="edit" size={17}/></button>{#if !(s.builtin || s.preset)}<button class="icon-button" title="Удалить" aria-label={'Удалить: '+s.name} onclick={() => openDialog('deleteStrategy',s)}><Icon name="trash" size={17}/></button>{/if}</div></td></tr>
              {/each}</tbody></table></div>
          {:else}<Empty icon="layers" title="Нет сохранённых стратегий" description="Настройки стратегии влияют только на сигналы и виртуальную оценку." action="Создать стратегию" onclick={() => openDialog('strategy')}/>{/if}
        </section>
      {:else if route === 'monitor'}
        <ScreenMonitor {server} {demo} local={localCapture} {connection}/>
      {:else if route === 'telegram'}
        <TelegramSettings status={telegramSettings} local={localCapture} {demo} {connection} {server} {watchlist} {strategies} onState={(value)=>{telegramSettings=value;void getStatus()}} onWatchlist={()=>goto('watchlist')} onMonitor={()=>goto('monitor')}/>
      {:else if route === 'settings'}
        <div class="settings-grid">
          <section class="panel content-panel settings-panel">
            <div class="panel-head"><div><div class="eyebrow">ПОДКЛЮЧЕНИЯ</div><h2>Рынок и мониторинг</h2></div><span class="item-symbol"><Icon name="server"/></span></div>
            {#if settings}
              <form class="settings-fields" onsubmit={(e)=>{e.preventDefault();void saveSettings()}}>
                <label class="field">Сервер<input list="server-values" maxlength="64" required autocomplete="off" bind:value={settingsDraft.server}/><datalist id="server-values">{#each servers as name}<option value={name}></option>{/each}</datalist></label>
                <label class="field">Период проверки, сек.<input type="number" min="60" max="3600" required bind:value={settingsDraft.poll_seconds}/></label>
                <label class="field">Комиссия, базисных пунктов<input type="number" min="0" max="10000" bind:value={settingsDraft.fee_bps} placeholder="Не задана"/><small>100 б.п. = 1%. Вводите подтверждённую комиссию.</small></label>
                <label class="checkbox"><input type="checkbox" bind:checked={settingsDraft.monitor_enabled}/> Мониторинг включён</label>
                <button class="button primary" type="submit" disabled={busy}><Icon name="check" size={17}/> Сохранить</button>
                {#if localCapture&&!demo}<button class="button secondary" type="button" onclick={()=>goto('monitor')}><Icon name="radar" size={17}/> Настройка монитора экрана</button>{/if}
              </form>
            {:else}<div class="settings-fields muted">Настройки доступны после подключения к ядру.</div>{/if}
          </section>
          <section class="panel content-panel settings-panel">
            <div class="panel-head"><div><div class="eyebrow">ВНЕШНИЙ ВИД</div><h2>Интерфейс</h2></div><span class="item-symbol"><Icon name="layers"/></span></div>
            <div class="settings-fields">
              <span class="field-label">Тема</span><div class="theme-choices" aria-label="Темы">{#each [['ice','Лёд'],['lagoon','Лагуна'],['graphite','Графит'],['violet','Фиолетовый']] as [value,name]}<button class:chosen={theme===value} aria-pressed={theme===value} onclick={() => changePalette(value)}><span class={'swatch '+value}></span>{name}</button>{/each}</div>
              <label class="field">Материал<select value={optical} onchange={(e)=>changeOptical(e.currentTarget.value)}><option value="standard">Liquid Glass</option><option value="minimal">Матовый · минимум эффектов</option></select></label>
              <div class="fx-controls"><label class="checkbox fx-master"><input type="checkbox" checked={visualFX} onchange={(e)=>saveGlass('visual_fx',e.currentTarget.checked)}/> Эффекты интерфейса</label><small>Мягкие световые волны при нажатии и подсветка курсора. Выключение не меняет материал, прозрачность или размытие стекла.</small>{#if hostVisualFX===false}<small>Эффекты временно выключены общим переключателем NEXORA. Ваш локальный выбор сохранён.</small>{/if}</div>
              <div class="material-controls" class:inactive={optical==='minimal'}>
                <label class="glass-slider"><span>Непрозрачность стекла <output>{glassOpacity}%</output></span><input aria-label="Непрозрачность стекла" type="range" min="30" max="90" step="5" style:--range-fill={(glassOpacity-30)/60*100+'%'} bind:value={glassOpacity} onchange={()=>saveGlass('glass_opacity',glassOpacity)} disabled={optical==='minimal'}/></label>
                <label class="glass-slider"><span>Размытие стекла <output>{glassBlur}%</output></span><input aria-label="Размытие стекла" type="range" min="0" max="100" step="5" style:--range-fill={glassBlur+'%'} bind:value={glassBlur} onchange={()=>saveGlass('glass_blur',glassBlur)} disabled={optical==='minimal'}/></label>
                <label class="checkbox glass-check"><input type="checkbox" checked={glassGlow} onchange={(e)=>saveGlass('glass_glow',e.currentTarget.checked)} disabled={optical==='minimal'||!effectiveFX}/> Мягкая подсветка при движении курсора</label>
                <small>Меняется прозрачность панелей, не текста. Матовый режим отключает оптические слои и подсветку курсора. Волны регулируются переключателем эффектов.</small>
                <button class="button tertiary reset-material" onclick={resetGlass}>Восстановить настройки стекла</button>
              </div>
              <span class="field-label">Навигация</span><div class="segmented left-aligned"><button class:chosen={isSimple} aria-pressed={isSimple} onclick={() => changeMode('simple')}>Простой</button><button class:chosen={!isSimple} aria-pressed={!isSimple} onclick={() => changeMode('advanced')}>Расширенный</button></div>
              {#if native?.windows}<label class="checkbox"><input type="checkbox" checked={native.autostart} onchange={(e)=>nativeSet('autostart',e.currentTarget.checked)}/> Запускать при входе в Windows</label>{/if}
              {#if native?.tray}<label class="checkbox"><input type="checkbox" checked={native.minimize_to_tray} onchange={(e)=>nativeSet('minimize_to_tray',e.currentTarget.checked)}/> Закрывать окно в системный трей</label>{/if}
              {#if native?.notification_supported}<label class="checkbox"><input type="checkbox" checked={native.windows_notifications} onchange={(e)=>nativeSet('windows_notifications',e.currentTarget.checked)}/> Системные уведомления Windows</label>{/if}
            </div>
          </section>

          <section class="panel content-panel settings-panel">
            <div class="panel-head"><div><div class="eyebrow">ХРАНИЛИЩЕ</div><h2>Данные</h2></div><span class="item-symbol"><Icon name="database"/></span></div>
            <div class="settings-fields"><p class="muted">Каталог, отдельные сделки, дневные агрегаты и объявления импортируются раздельно.</p><button class="button secondary" onclick={() => openDialog('import')}><Icon name="upload" size={17}/> Импорт CSV или JSON</button>{#if localCapture&&!demo}<button class="button secondary" onclick={() => openDialog('capture')}><Icon name="upload" size={17}/> Импорт снимка или текста</button>{/if}<button class="button secondary" onclick={() => saveFile('export')}><Icon name="download" size={17}/> Экспорт в JSON</button><button class="button secondary" onclick={() => saveFile('backup')}><Icon name="shield" size={17}/> Резервная копия SQLite</button><small class="muted">Восстановление выполняется при остановленном ядре. См. инструкцию по резервному копированию.</small></div>
          </section>
          <section class="panel content-panel settings-panel">
            <div class="panel-head"><div><div class="eyebrow">СОСТОЯНИЕ</div><h2>Диагностика</h2></div><span class="item-symbol"><Icon name="pulse"/></span></div>
            <div class="settings-fields"><div class="detail-list">
              <div><span>Ядро</span><b>{connectionLabel}</b></div><div><span>Мониторинг</span><b>{status?.monitor?.enabled ? 'Включён' : 'Выключен'}</b></div>
              <div><span>Последняя проверка</span><b>{time(status?.monitor?.last_poll)}</b></div><div><span>Источник объявлений</span><b>{demo ? 'Демонстрационный' : liveEnabled ? 'Подключён' : 'Не подключён'}</b></div>
              <div><span>Telegram</span><b>{status?.telegram?.configured ? 'Настроен' : 'Не настроен'}</b></div>
              {#if status?.monitor?.last_error}<div><span>Ошибка мониторинга</span><b class="danger">{status.monitor.last_error}</b></div>{/if}
              </div>
              <div class="line-note compact"><Icon name="shield" size={17}/> Личный Telegram подключается в отдельном разделе и хранит токен защищённо на этом компьютере.</div><button class="button secondary" onclick={()=>goto('telegram')}><Icon name="telegram" size={17}/> Настройка Telegram</button>
              {#if diagnostics}<details class="diagnostic-details"><summary>Технические подробности</summary><pre>{JSON.stringify(diagnostics,null,2)}</pre></details>{/if}
              <div class="button-row"><button class="button tertiary" disabled={busy || connection !== 'ready'} onclick={pauseResume}>{status?.monitor?.enabled ? 'Приостановить' : 'Включить'} мониторинг</button><button class="button tertiary" onclick={loadView}><Icon name="refresh" size={16}/> Обновить</button></div>
            </div>
          </section>
        </div>
      {:else if route === 'notifications'}
        <section class="panel content-panel"><div class="panel-head"><div><div class="eyebrow">ЛИЧНЫЕ ОПОВЕЩЕНИЯ</div><h2>Уведомления VEXORA</h2></div><button class="button secondary" onclick={()=>goto('telegram')}><Icon name="telegram" size={17}/> Telegram</button></div>
          {#if notifications.length}
            <div class="compact-list notifications-list">
              {#each notifications as n (n.id)}
                <div class="compact-row"><span class="item-symbol"><Icon name="bell" size={18}/></span><span class="compact-copy"><b>{n.title ?? n.name ?? label(n.kind)}</b><span>{n.message ?? n.body ?? n.text ?? (label(n.kind) + ' · ' + money(n.price))}</span>{#if n.market_evidence?.sales_count}<small>Записей продаж: {number(n.market_evidence.sales_count)} · {time(n.market_evidence.sale_data_through)} · {(n.market_evidence.sale_sources||[]).join(', ')} · достоверность {percent(n.confidence)}</small>{/if}<small>{time(n.created_at ?? n.sent_at)}</small></span>{#if !isRead(n)}<button class="button tertiary" disabled={busy} onclick={() => markRead(n)} title="Отметить прочитанным"><Icon name="check" size={17}/> Прочитано</button>{:else}<span class="badge quiet">Прочитано</span>{/if}</div>
              {/each}
            </div>
          {:else}<Empty icon="bell" title={loading ? 'Загружаем центр уведомлений' : 'Уведомлений пока нет'} description="Рыночные события появятся здесь. Виртуальные сделки не исполняются в игре."/>{/if}
        </section>
      {/if}
    {/if}
    <footer class="page-footer"><span>VEXORA <span class="version">v{status?.version ?? '0.1.0'}</span></span><span>Data. Value. Insight.</span></footer>
  </main>

  {#if isSimple}
    <nav class="bottom-dock glass" aria-label="Быстрая навигация">
      {#each navigation.filter((n)=>simpleIds.includes(n.id)) as n}
        <button class:selected={route===n.id} aria-current={route === n.id ? 'page' : undefined} onclick={() => goto(n.id)}><Icon name={n.icon} size={20}/><span>{n.short}</span></button>
      {/each}
    </nav>
  {/if}

  {#if toast}<div class="toast" role="status"><Icon name="info" size={18}/><span>{toast}</span><button class="icon-button" aria-label="Закрыть сообщение" onclick={() => toast=''}><Icon name="close" size={16}/></button></div>{/if}

  <dialog bind:this={dialog} class="modal glass" class:capture-modal={modal==='capture'} oncancel={(e) => { if (modal === 'onboard') { e.preventDefault(); void finishOnboarding(true) } }} onclose={() => { if (modal) closeDialog() }} aria-labelledby="dialog-title">
    {#if modal}
      <div class="modal-head"><div><span class="eyebrow">{modal==='onboard' ? 'ПЕРВЫЙ ЗАПУСК' : 'VEXORA / ' + server.toUpperCase()}</span><h2 id="dialog-title">{({
        onboard:'Добро пожаловать', auth:'Доступ к ядру', watch:'Настроить товар', opportunity:'Рыночная возможность', newPortfolio:'Новый портфель', buy:'Виртуальная покупка', sell:'Виртуальная продажа', reset:'Сброс портфеля', strategy:'Условия стратегии', deleteStrategy:'Удалить стратегию', import:'Импорт данных', capture:'Снимок рынка',
      })[modal]}</h2></div><button class="icon-button" aria-label="Закрыть окно" onclick={() => modal === 'onboard' ? void finishOnboarding(true) : closeDialog()}><Icon name="close"/></button></div>
      {#if modal === 'onboard'}
        <div class="onboard-brand"><img src={LOGO} alt="" width="56" height="56"/><div><b>VEXORA</b><p>Data. Value. Insight.</p></div></div>
        <p class="modal-copy">VEXORA не покупает товары и не управляет игрой. Добавь данные, затем выбери товары для анализа.</p>
        <form class="modal-form" onsubmit={(e)=>{e.preventDefault();void finishOnboarding()}}>
          <label class="field">Сервер<input required maxlength="64" autocomplete="off" bind:value={onboardingServer}/></label>
          <div class="choice-cards"><button type="button" class:chosen={isSimple} aria-pressed={isSimple} onclick={() => changeMode('simple',false)}><Icon name="overview"/><b>Простой</b><small>Избранное, сигналы и уведомления</small></button><button type="button" class:chosen={!isSimple} aria-pressed={!isSimple} onclick={() => changeMode('advanced',false)}><Icon name="analytics"/><b>Расширенный</b><small>Аналитика, настройки и симуляция</small></button></div>
          <button class="button primary" type="submit" disabled={busy}>Начать работу <Icon name="arrow" size={17}/></button>
        </form>
      {:else if modal === 'auth'}
        <form class="modal-form" onsubmit={(e)=>{e.preventDefault();void approveAuth()}}>
          <p class="modal-copy">Введите токен ядра VPS. Токен хранится только до закрытия или перезагрузки окна.</p><label class="field">Токен доступа<input type="password" required autocomplete="off" spellcheck="false" bind:value={authToken}/></label><button class="button primary" type="submit">Подключиться</button>
        </form>
      {:else if modal === 'watch'}
        <form class="modal-form" onsubmit={(e)=>{e.preventDefault();void saveWatch()}}>
          <p class="modal-copy">{modalItem?.name ?? modalItem?.item_id}</p>
          <div class="form-grid"><label class="field">Целевая цена<input type="number" min="1" step="1" placeholder="Без порога" bind:value={form.target_price}/></label><label class="field">Мин. чистая прибыль<input type="number" min="0" step="1" placeholder="Без порога" bind:value={form.min_profit}/></label><label class="field">Мин. скидка, %<input type="number" min="0" max="100" step=".01" placeholder="Без порога" bind:value={form.min_discount_pct}/></label>
          <label class="field">Стратегия<select bind:value={form.strategy_id}><option value="">По умолчанию</option>{#each strategies as s}<option value={s.id}>{s.name}</option>{/each}</select></label></div>
          <label class="checkbox"><input type="checkbox" bind:checked={form.enabled}/> Отслеживать товар</label><button class="button primary" type="submit" disabled={busy}>Сохранить</button>
        </form>
      {:else if modal === 'opportunity'}
        <p class="modal-copy"><b>{modalItem?.name ?? modalItem?.item_id}</b> · {label(modalItem?.kind)}</p>
        <div class="detail-list modal-details">
          <div><span>{modalItem?.detail?.quote_basis==='visible_unit_ask'?'Цена за 1 шт.':'Цена объявления'}</span><b>{money(modalItem?.price)}</b></div><div><span>Рыночная медиана</span><b>{money(modalItem?.market_price)}</b></div>
          <div><span>Скидка / чистая прибыль</span><b>{percent(modalItem?.discount_pct)} / {money(modalItem?.net_profit)}</b></div><div><span>Достоверность</span><b>{percent(modalItem?.confidence)}</b></div>
          <div><span>Источник / ID</span><b>{modalItem?.source==='manual:screen-monitor'?'Экран · OCR / ID лота не считывался':label(modalItem?.source)+' / '+(modalItem?.listing_id ?? '—')}</b></div>
          <div><span>Источник видел</span><b>{time(modalItem?.observed_at)}</b></div><div><span>Время обнаружения</span><b>{time(modalItem?.detected_at)}</b></div>
        </div>
        <div class="line-note compact"><Icon name="info" size={17}/> Цена и доступность относятся к моменту наблюдения. Без живого источника перепроверить актуальность нельзя.</div>
        {#if modalItem?.detail?.quote_basis==='visible_unit_ask'}<div class="line-note compact">Размер лота не считывался. Скидка и прибыль рассчитаны за одну единицу; это не подтверждённое предложение о продаже.</div>{/if}
        {#if modalItem?.detail?.sales_count}<div class="line-note compact">Записей продаж: {number(modalItem.detail.sales_count)} · по {time(modalItem.detail.sale_data_through)} · источники: {(modalItem.detail.sale_sources||[]).join(', ')} · OCR {percent(modalItem.detail.ocr_confidence)}.</div>{/if}
        {#if listingReview}
          <div class="detail-list modal-details"><div><span>Актуальность</span><b>Не подтверждена · последнее наблюдение</b></div><div><span>Последняя известная цена</span><b>{money(listingReview.latest?.price)}</b></div></div>
          {#if listingReview.history?.length}<div class="table-wrap"><table><thead><tr><th>Наблюдение</th><th>Цена</th><th>Кол-во</th></tr></thead><tbody>{#each listingReview.history.slice(0,8) as row}<tr><td>{time(row.observed_at)}</td><td>{money(row.price)}</td><td>{row.quote_basis==='visible_unit_ask'?'Не считано':number(row.quantity)}</td></tr>{/each}</tbody></table></div>{/if}
        {/if}
        {#if embedded && safeImage(modalItem?.url ?? modalItem?.listing_url)}
          <label class="field">Ссылка источника<input aria-label="Ссылка источника" readonly value={safeImage(modalItem?.url ?? modalItem?.listing_url)} onclick={(e) => e.currentTarget.select()}/><small>Скопируйте ссылку и откройте её в браузере. Встроенный модуль не создаёт всплывающие окна.</small></label>
        {/if}
        <div class="modal-actions button-row">
          <button class="button secondary" disabled={busy} onclick={reviewListing}>Последнее наблюдение</button>
          {#if modalItem?.detail?.quote_basis!=='visible_unit_ask'}<button class="button primary" onclick={() => openDialog(portfolios.length ? 'buy' : 'newPortfolio',modalItem)}><Icon name="wallet" size={17}/> В симуляцию</button>{/if}
          <button class="button secondary" onclick={() => { const item=modalItem; closeDialog(); void startAnalytics(item) }}>История цен</button>{#if !embedded && safeImage(modalItem?.url ?? modalItem?.listing_url)}<a class="button tertiary" href={safeImage(modalItem?.url ?? modalItem?.listing_url)} rel="noopener noreferrer" target="_blank"><Icon name="external" size={16}/> Источник</a>{/if}
          <button class="button tertiary" disabled={busy} onclick={() => hideOpportunity(modalItem)}>{modalItem?.status==='ignored' ? 'Вернуть' : 'Игнорировать'}</button>
        </div>
      {:else if modal === 'newPortfolio'}
        <form class="modal-form" onsubmit={(e)=>{e.preventDefault();void createPortfolio()}}>
          <label class="field">Название<input required maxlength="80" placeholder="Например, Редкие авто" bind:value={form.name}/></label><label class="field">Стартовый баланс<input type="number" min="1" step="1" required bind:value={form.balance}/></label><label class="field">Комиссия симуляции, б.п.<input type="number" min="0" max="10000" step="1" placeholder="Использовать настройки ядра" bind:value={form.fee_bps}/><small>100 б.п. = 1%. Без заданной комиссии нельзя рассчитать чистый результат продажи.</small></label><label class="field">Сценарий<select bind:value={form.scenario}>{#each scenarioOptions as s}<option value={s}>{label(s)}</option>{/each}</select><small>{scenarioHelp[form.scenario]}</small></label><button class="button primary" type="submit" disabled={busy}>Создать портфель</button>
        </form>
      {:else if modal === 'buy' || modal === 'sell'}
        <form class="modal-form" onsubmit={(e)=>{e.preventDefault();void (modal==='buy' ? buy() : sell())}}>
          {#if modal === 'buy'}
            <label class="field">Виртуальный портфель<select bind:value={form.portfolio_id} required><option value="">Выберите портфель</option>{#each portfolios as p}<option value={p.id}>{p.name} · {money(p.balance)}</option>{/each}</select></label>
            {#if modalItem}<p class="modal-copy">{modalItem.name ?? modalItem.item_id}</p>{:else}<label class="field">Товар<select aria-label="Товар" bind:value={form.item_id} required><option value="">Выберите товар</option>{#each catalog as i}<option value={i.item_id}>{i.name}</option>{/each}</select></label>{/if}
          {:else}<p class="modal-copy">{sellLot?.name ?? sellLot?.item_id}</p>{/if}
          <div class="form-grid"><label class="field">Цена за единицу<input type="number" min="1" step="1" required bind:value={form.price}/></label><label class="field">Количество<input type="number" min="1" max={modal==='sell' ? sellLot?.quantity : undefined} step="1" required bind:value={form.quantity}/></label></div>
          <div class="line-note compact"><Icon name="shield" size={17}/> Только симуляция. В игре ничего не произойдёт.</div>
          {#if modal === 'sell' && modeledOutcome}<div class="line-note compact" role="status"><Icon name="info" size={17}/> {modeledOutcome.side === 'sell' || modeledOutcome.trade || modeledOutcome.filled ? 'Модельная продажа записана.' : 'Исполнение по модели не подтверждено.'} {modeledOutcome.reason ?? ''}</div>{/if}
          <div class="button-row"><button class="button primary" type="submit" disabled={busy}>{modal==='buy' ? 'Купить виртуально' : 'Продать виртуально'}</button>
          {#if modal==='sell' && numeric(sellLot?.estimated_resale)}<button class="button secondary" type="button" disabled={busy || !!(modeledOutcome?.trade || modeledOutcome?.side === 'sell')} onclick={modelResale}>Применить сценарий</button>{/if}</div>
        </form>
      {:else if modal === 'reset'}
        <div class="modal-form"><p class="modal-copy">Операции и виртуальный склад портфеля будут сброшены, а баланс вернётся к начальному.</p><label class="checkbox"><input type="checkbox" bind:checked={confirmedReset}/> Подтверждаю сброс этого портфеля</label><button class="button secondary danger" disabled={!confirmedReset || busy} onclick={resetPortfolio}>Сбросить</button></div>
      {:else if modal === 'strategy'}
        <form class="modal-form" onsubmit={(e)=>{e.preventDefault();void saveStrategy()}}>
          <label class="field">Название<input required maxlength="100" bind:value={form.name}/></label>
          <div class="form-grid">
            <label class="field">Мин. скидка, %<input type="number" min="0" max="100" step=".01" bind:value={form.min_discount_pct}/></label>
            <label class="field">Мин. чистая прибыль<input type="number" min="0" step="1" bind:value={form.min_net_profit}/></label>
            <label class="field">Мин. доходность, %<input type="number" min="0" step=".01" bind:value={form.min_roi_pct}/></label>
            <label class="field">Макс. цена покупки<input type="number" min="1" step="1" bind:value={form.max_price}/></label>
            <label class="field">Мин. количество продаж<input type="number" min="1" step="1" bind:value={form.min_sales}/></label>
            <label class="field">Макс. возраст статистики, ч<input type="number" min="1" step="1" bind:value={form.max_stat_age_hours}/></label>
            <label class="field">Мин. ликвидность<input type="number" min="0" step=".01" bind:value={form.min_liquidity}/></label>
            <label class="field">Целевая цена<input type="number" min="1" step="1" bind:value={form.target_price}/></label>
            <label class="field">Мин. достоверность, %<input type="number" min="0" max="100" step="1" bind:value={form.min_confidence}/></label>
            <label class="field">Категории через запятую<input bind:value={form.categories}/></label>
          </div>
          <label class="field">Исключить ID через запятую<input bind:value={form.excluded_items}/></label>
          <button class="button primary" type="submit" disabled={busy}>Сохранить стратегию</button>
        </form>
      {:else if modal === 'deleteStrategy'}
        <div class="modal-form"><p class="modal-copy">Удалить «{modalItem?.name}»? Это действие не удаляет данные о товарах.</p><button class="button secondary danger" onclick={deleteStrategy} disabled={busy}>Удалить стратегию</button></div>
      {:else if modal === 'capture'}
        <CaptureImport {server} onSaved={async (outcome)=>{if(outcome.accepted)await loadView()}}/>
      {:else if modal === 'import'}
        {#if localCapture&&!demo}<button class="button secondary" onclick={()=>openDialog('capture')}><Icon name="upload" size={17}/> Вместо CSV: проверка снимка или текста</button>{/if}
        <form class="modal-form" onsubmit={(e)=>{e.preventDefault();void importRows()}}>
          <p class="modal-copy">Используйте данные из разрешённых источников. Загруженные объявления не превращаются в подтверждённые продажи.</p>
          <label class="field">Тип данных<select bind:value={importKind}><option value="catalog">Каталог</option><option value="sales">Подтверждённые продажи</option><option value="listings">Наблюдения объявлений</option><option value="aggregates">Дневные агрегаты</option></select></label>
          <label class="field">Выбрать файл<input type="file" accept=".csv,.json,text/csv,application/json" onchange={importFile}/></label>
          <label class="field">Или вставить CSV / JSON<textarea rows="5" spellcheck="false" placeholder={({
            catalog:'server,item_id,name,category',sales:'server,item_id,sale_id,price,sold_at,quantity',listings:'server,item_id,id,price,observed_at',aggregates:'server,item_id,date,sales_count,avg_price',
          })[importKind]} bind:value={importText}></textarea><small>{importFilename ? importFilename + ' · ' : ''}Формат: UTF-8, CSV с заголовками или массив JSON.</small></label>
          {#if importError}<p class="form-error" role="alert">{importError}</p>{/if}
          {#if importResult}<div class="notice"><Icon name="check" size={17}/><p>Импорт выполнен{numeric(importResult.imported ?? importResult.inserted ?? importResult.count) ? ': ' + number(importResult.imported ?? importResult.inserted ?? importResult.count) + ' записей' : ''}.</p></div>{/if}
          <button class="button primary" type="submit" disabled={busy || !importText.trim()}><Icon name="upload" size={17}/> Импортировать</button>
        </form>
      {/if}
      {#if actionError}<p class="form-error" role="alert">{actionError}</p>{/if}
    {/if}
  </dialog>
</div>
