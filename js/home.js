'use strict';
const nav = document.querySelector('#nav');
const toggle = document.querySelector('#toggle');
function setMenu(open) {
  nav.classList.toggle('open', open);
  toggle.setAttribute('aria-expanded', String(open));
}
toggle.onclick = () => setMenu(!nav.classList.contains('open'));
nav.onclick = () => setMenu(false);
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && nav.classList.contains('open')) {
    setMenu(false);
    toggle.focus();
  }
});
document.documentElement.classList.add('js');
const video = document.querySelector('video');
const button = document.querySelector('.start-film');
function start() {
  button.hidden = true;
  video.controls = true;
  video.focus({preventScroll:true});
  video.play().catch(() => { video.controls = true; });
}
video.controls = false;
button.hidden = false;
button.onclick = start;
video.addEventListener('ended', () => {
  video.controls = false;
  button.hidden = false;
});
