// A single, native disclosure menu works on both desktop and mobile.
(() => {
  const menu = document.querySelector('.doc-menu')
  if (!menu) return
  const small = window.matchMedia('(max-width: 760px)')
  const current = menu.querySelector('[aria-current="page"]')
  const adapt = () => {
    menu.open = !small.matches
    if (menu.open && current) {
      const nav = menu.querySelector('nav')
      const item = current.getBoundingClientRect()
      const box = nav.getBoundingClientRect()
      if (item.bottom > box.bottom) nav.scrollTop += item.bottom - box.bottom + 18
    }
  }
  adapt()
  small.addEventListener('change', adapt)

  // A bookmark can refer to a paragraph inside a collapsed troubleshooting section.
  function reveal() {
    if (!location.hash) return
    let id
    try { id = decodeURIComponent(location.hash.slice(1)) } catch { return }
    const node = document.getElementById(id)
    if (!node) return
    const detail = node.closest('main details')
    if (detail) {
      detail.open = true
      node.scrollIntoView({ block: 'start' })
    }
  }
  reveal()
  window.addEventListener('hashchange', reveal)
})()
