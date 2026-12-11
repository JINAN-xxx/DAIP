const visual = document.querySelector('.hero-visual');
const frames = [...visual.querySelectorAll('.hero-frames img')];
const choices = [...visual.querySelectorAll('.hero-choices button')];
const caption = visual.querySelector('.hero-caption');
const playback = visual.querySelector('.hero-playback');
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

let current = 0;
let playing = !reducedMotion.matches;
let visible = true;
let hovering = false;
let rotationTimer;

function selectFrame(next) {
  current = next;
  frames.forEach((frame, index) => {
    const selected = index === current;
    frame.classList.toggle('is-current', selected);
    frame.setAttribute('aria-hidden', String(!selected));
    choices[index].setAttribute('aria-pressed', String(selected));
  });
  caption.textContent = 'DAIP ' + choices[current].textContent.trim();
}

function scheduleRotation() {
  clearTimeout(rotationTimer);
  const rotating = playing && visible && !hovering && !document.hidden;
  visual.toggleAttribute('data-rotating', rotating);
  if (rotating) {
    rotationTimer = setTimeout(() => {
      selectFrame((current + 1) % frames.length);
      scheduleRotation();
    }, 7000);
  }
}

function setPlaying(next) {
  playing = next;
  playback.toggleAttribute('data-paused', !playing);
  playback.textContent = playing ? '暂停' : '播放';
  playback.setAttribute('aria-label', playing ? '暂停轮播' : '播放轮播');
  scheduleRotation();
}

choices.forEach((choice, index) => {
  choice.addEventListener('click', () => {
    setPlaying(false);
    selectFrame(index);
  });
  choice.addEventListener('focus', () => {
    if (choice.matches(':focus-visible')) setPlaying(false);
  });
});

playback.addEventListener('click', () => setPlaying(!playing));
visual.querySelector('.hero-window').addEventListener('pointerenter', (event) => {
  if (event.pointerType !== 'mouse') return;
  hovering = true;
  scheduleRotation();
});
visual.querySelector('.hero-window').addEventListener('pointerleave', () => {
  hovering = false;
  scheduleRotation();
});
document.addEventListener('visibilitychange', scheduleRotation);
reducedMotion.addEventListener('change', (event) => {
  if (event.matches) setPlaying(false);
});

if ('IntersectionObserver' in window) {
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    scheduleRotation();
  }).observe(visual);

  if (!reducedMotion.matches) {
    const reveal = new IntersectionObserver((entries, observer) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        entry.target.classList.add('home-arriving');
        observer.unobserve(entry.target);
      });
    }, { threshold: .12 });
    document.querySelectorAll('.entry-paths .doc-card, .architecture-diagram')
      .forEach((section) => reveal.observe(section));
  }
}

visual.querySelector('.hero-controls').hidden = false;
setPlaying(playing);

const providerMarquee = document.querySelector('.provider-marquee');
const providerPlayback = providerMarquee.querySelector('.provider-playback');
let providersPaused = false;
let providersVisible = true;

function updateProviderMotion() {
  providerMarquee.toggleAttribute('data-moving',
    providersVisible && !providersPaused && !document.hidden && !reducedMotion.matches);
}

providerMarquee.setAttribute('data-ready', '');
providerPlayback.hidden = false;
providerPlayback.addEventListener('click', () => {
  providersPaused = !providersPaused;
  providerPlayback.textContent = providersPaused ? '继续厂商滚动' : '暂停厂商滚动';
  updateProviderMotion();
});
document.addEventListener('visibilitychange', updateProviderMotion);
reducedMotion.addEventListener('change', updateProviderMotion);
if ('IntersectionObserver' in window) {
  new IntersectionObserver(([entry]) => {
    providersVisible = entry.isIntersecting;
    updateProviderMotion();
  }).observe(providerMarquee);
}
updateProviderMotion();

const tour = document.querySelector('.showcase');
const tourTabs = tour.querySelector('.tour-tabs');
const tourPreview = tour.querySelector('.tour-preview');
const tourChoices = [...tourTabs.querySelectorAll('a[href^="#"]')];
const tourPanels = tourChoices.map((choice) => document.getElementById(choice.hash.slice(1)));
let activeTour = -1;
let tourFrame = null;

function positionTourMarker() {
  const choice = tourChoices[activeTour];
  const inset = Math.min(14, choice.offsetHeight / 4);
  tourTabs.style.setProperty('--tour-marker-offset', (choice.offsetTop + inset) + 'px');
  tourTabs.style.setProperty('--tour-marker-height', Math.max(0, choice.offsetHeight - inset * 2) + 'px');
}

function updateTour() {
  tourFrame = null;
  const line = window.innerHeight * .43;
  let next = 0;
  for (let index = 1; index < tourPanels.length; index++) {
    if (tourPanels[index].getBoundingClientRect().top > line) break;
    next = index;
  }
  if (next !== activeTour) {
    activeTour = next;
    tourChoices.forEach((choice, index) => {
      const current = index === next;
      if (current) choice.setAttribute('aria-current', 'location');
      else choice.removeAttribute('aria-current');
      tourPanels[index].classList.toggle('is-current', current);
    });
  }
  positionTourMarker();
}

function scheduleTourUpdate() {
  if (tourFrame === null) tourFrame = requestAnimationFrame(updateTour);
}

tourChoices.forEach((choice, index) => {
  choice.addEventListener('click', (event) => {
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (window.location.hash !== choice.hash) history.pushState(null, '', choice.hash);
    tourPanels[index].scrollIntoView({ block: 'start', behavior: reducedMotion.matches ? 'instant' : 'smooth' });
  });
});

updateTour();
tourPreview.setAttribute('data-scroll-ready', '');
window.addEventListener('scroll', scheduleTourUpdate, { passive: true });
window.addEventListener('resize', scheduleTourUpdate);
document.fonts.ready.then(scheduleTourUpdate);

const installerLink = document.querySelector('.hero-actions a[download]');
fetch(installerLink.href, { method: 'HEAD', cache: 'no-cache' })
  .then((response) => {
    const type = response.headers.get('Content-Type');
    if (response.ok && (type === 'application/octet-stream' || type === 'application/x-msdownload')) {
      installerLink.hidden = false;
    }
  })
  .catch(() => {
    // A deployment can publish the guide without hosting a Windows installer.
  });
