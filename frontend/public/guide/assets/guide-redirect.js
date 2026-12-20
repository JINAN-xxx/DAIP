// Retired pages map only to fixed, local destinations from the guide catalogue.
const target = document.getElementById('destination')
const sections = JSON.parse(target.dataset.sections)
let id = ''
try { id = decodeURIComponent(location.hash.slice(1)) } catch { /* Use the article entry. */ }
const link = Object.hasOwn(sections, id) ? sections[id] : target.href
location.replace(link)
