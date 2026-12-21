// Keep all instructions and images in the HTML for print, offline help and no-script readers.
(() => {
  const tour = document.querySelector('.tour')

  const button = (text, action) => {
    const node = document.createElement('button')
    node.type = 'button'
    node.textContent = text
    node.addEventListener('click', action)
    return node
  }
  for (const sample of document.querySelectorAll('.tour-prompt')) {
    const text = sample.querySelector('span')
    const copy = button('复制示例', async () => {
      let ok = false
      try {
        await navigator.clipboard.writeText(text.textContent)
        ok = true
      } catch {
        // Local HTTP and file previews may lack the asynchronous Clipboard API.
        const selection = window.getSelection()
        selection.selectAllChildren(text)
        try { ok = document.execCommand('copy') } catch { /* Leave the text selected. */ }
        if (ok) selection.removeAllRanges()
      }
      copy.textContent = ok ? '已复制' : '请手动复制'
      setTimeout(() => { copy.textContent = '复制示例' }, 2200)
    })
    copy.setAttribute('aria-live', 'polite')
    sample.append(copy)
  }

  if (!tour) return
  const steps = Array.from(tour.querySelectorAll('.tour-step'))
  const tabs = document.createElement('div')
  tabs.className = 'tour-tabs'
  tabs.setAttribute('role', 'tablist')
  tabs.setAttribute('aria-label', '操作步骤')
  const controls = steps.map((step, index) => {
    const title = step.querySelector('h3').textContent
    const tab = button(title, () => select(index))
    const number = document.createElement('span')
    number.textContent = index + 1
    tab.prepend(number)
    tab.id = 'tab-' + step.id
    tab.setAttribute('role', 'tab')
    tab.setAttribute('aria-controls', step.id)
    step.setAttribute('role', 'tabpanel')
    step.setAttribute('aria-labelledby', tab.id)
    step.tabIndex = 0
    if (index) tabs.append(document.createElement('i'))
    tabs.append(tab)
    return tab
  })
  tour.prepend(tabs)
  const extended = tour.classList.contains('tour-extended')
  const shortcuts = document.querySelectorAll('.toc a[href^="#"]')
  const footer = document.createElement('div')
  footer.className = 'tour-footer'
  const tools = document.createElement('div')
  tools.className = 'tour-tools'
  let active = 0
  const previous = button('上一步', () => select(active - 1))
  const next = button('下一步 →', () => {
    if (active < steps.length - 1) select(active + 1)
    else location.href = tour.dataset.finish || '../intro/index.html'
  })
  next.className = 'tour-next'
  tools.append(previous, next)
  const zoom = button('查看大图', () => steps[active].querySelector('.tour-image').click())
  zoom.className = 'tour-zoom'
  footer.append(zoom, tools)
  tour.append(footer)

  function select(index, navigate = true) {
    active = index
    steps.forEach((step, i) => {
      step.hidden = i !== index
      if (!step.hidden) step.querySelector('img').loading = 'eager'
      controls[i].setAttribute('aria-selected', String(i === index))
      controls[i].toggleAttribute('data-complete', i < index)
      controls[i].tabIndex = i === index ? 0 : -1
    })
    zoom.hidden = steps[index].querySelectorAll('.tour-image').length > 1
    previous.hidden = index === 0
    next.textContent = index === steps.length - 1 ? (tour.dataset.cta || '任务导航') + ' →' : '下一步 →'
    if (extended && index === 5) next.textContent = '团队上架 →'
    if (extended && index === 6) next.textContent = 'API 接入 →'
    if (steps[index].id === 'kb-query') next.textContent = '按需邀请 →'
    const anchor = '#' + steps[index].id
    for (const link of shortcuts) {
      if (link.getAttribute('href') === anchor) link.setAttribute('aria-current', 'step')
      else link.removeAttribute('aria-current')
    }
    if (navigate && location.hash !== anchor) history.pushState(null, '', anchor)
    if (navigate) {
      controls[index].focus({ preventScroll: true })
      const header = document.querySelector('header')
      if (tabs.getBoundingClientRect().top < header.offsetHeight) {
        tour.scrollIntoView({ block: 'start' })
      }
    }
  }
  tabs.addEventListener('keydown', event => {
    const targets = {
      ArrowLeft: (active + steps.length - 1) % steps.length,
      ArrowRight: (active + 1) % steps.length,
      Home: 0,
      End: steps.length - 1
    }
    if (!Object.hasOwn(targets, event.key)) return
    event.preventDefault()
    select(targets[event.key])
  })
  function followHash() {
    let id
    try { id = decodeURIComponent(location.hash.slice(1)) } catch { return }
    const target = document.getElementById(id)
    if (!target) {
      if (!location.hash) select(0, false)
      return
    }
    const index = steps.indexOf(target.closest('.tour-step'))
    if (index < 0) {
      if (target === tour) select(0, false)
      else for (const link of shortcuts) link.removeAttribute('aria-current')
      return
    }
    select(index, false)
    if (target.tagName === 'DETAILS') target.open = true
    const top = target === steps[index] ? tour : target
    requestAnimationFrame(() => {
      if (target === steps[index]) controls[index].focus({ preventScroll: true })
      top.scrollIntoView({ block: 'start' })
    })
  }
  select(0, false)
  followHash()
  window.addEventListener('hashchange', followHash)

  const dialog = document.createElement('dialog')
  if (typeof dialog.showModal !== 'function') return
  dialog.className = 'tour-dialog'
  dialog.setAttribute('aria-labelledby', 'image-title')
  const bar = document.createElement('div')
  bar.className = 'tour-tools'
  const title = document.createElement('strong')
  title.id = 'image-title'
  const frame = document.createElement('div')
  frame.className = 'tour-focus'
  const image = document.createElement('img')
  const scale = button('放大', toggleSize)
  function toggleSize() {
    const enlarged = frame.classList.toggle('enlarged')
    scale.textContent = enlarged ? '适应窗口' : '放大'
    if (enlarged) {
      const [x, y] = image.dataset.focus.split(',').map(Number)
      frame.scrollLeft = x * frame.scrollWidth - frame.clientWidth / 2
      frame.scrollTop = y * frame.scrollHeight - frame.clientHeight / 2
    }
  }
  bar.append(title, scale, button('关闭', () => dialog.close()))
  image.addEventListener('click', toggleSize)
  frame.append(image)
  dialog.append(bar, frame)
  document.body.append(dialog)
  dialog.addEventListener('click', event => {
    if (event.target === dialog) dialog.close()
  })
  for (const link of tour.querySelectorAll('.tour-image')) {
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return
      event.preventDefault()
      const thumbnail = link.querySelector('img')
      image.src = link.href
      image.alt = thumbnail.alt
      image.dataset.focus = thumbnail.dataset.focus || '0.5,0.5'
      image.style.setProperty('--zoom-width', Number(thumbnail.getAttribute('width')) / 2 + 'px')
      const detail = link.closest('details')
      title.textContent = detail
        ? detail.querySelector('summary').textContent
        : steps[active].querySelector('h3').textContent
      frame.classList.remove('enlarged')
      scale.textContent = '放大'
      dialog.showModal()
      if (window.innerWidth <= 760) toggleSize()
    })
  }
})()
