const sidebar = document.querySelector('.desktop-menu > nav');
if (sidebar && sidebar.clientHeight > 0) {
  const current = sidebar.querySelector('[aria-current="page"]');
  if (current) {
    const sidebarRect = sidebar.getBoundingClientRect();
    const itemRect = current.getBoundingClientRect();
    if (itemRect.bottom > sidebarRect.bottom || itemRect.top < sidebarRect.top) {
      sidebar.scrollTop += itemRect.top - sidebarRect.top - sidebar.clientHeight / 3;
    }
  }
}
