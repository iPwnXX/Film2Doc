'use strict';

// Chinese overlays in source coordinates (left, top, right, bottom in thousandths).
// A still can appear on a cover, in a figure and in the full-size viewer.
const subtitleRegions = {
  '6cd26f6ba6c0ae780a12.jpg': [[439,886,561,954]],
  'b6dda315aefdf9bb985e.jpg': [[382,904,618,981]],
  'up-21.jpg': [[350,900,650,965]],
  'up-28.jpg': [[338,900,662,965]],
  '4e1ac01e93ee64da914d.jpg': [[422,17,578,88]],
  '652697d5f9d57e260ce3.jpg': [[422,17,578,88]],
  'c080664971cc19db84b9.jpg': [[437,17,563,87],[464,874,536,942]],
  'a631399e60665dc8b163.jpg': [[464,875,536,942]],
  'e16f3be2bbd8b5e20570.jpg': [[478,873,522,943]],
  'd2779bc291da02f1f65e.jpg': [[452,15,548,88]],
  'a260b74f26f88fbf3f67.jpg': [[397,875,603,946]],
  'beb38732c49a9bf04b2f.jpg': [[362,875,638,946]],
  '7974b54a8b951048076f.jpg': [[363,886,637,954]],
  'bf8dfd2a27bc39e4ebd5.jpg': [[424,867,576,944]],
  '12fc6cfe2b4f288e2dcc.jpg': [[381,904,619,981]],
  '429b5b05f52d860066c4.jpg': [[366,904,634,981]],
  '5984c8a5111bbe52b893.jpg': [[359,866,641,945]],
  'f472cdfcb0da2dd45eab.jpg': [[425,866,575,945]],
  '74fb3abbfbd596d5294b.jpg': [[92,697,274,776],[320,873,680,947]],
  '264ea8b2c648d24c2283.jpg': [[368,759,632,835],[350,879,650,947]],
  'e2e062ac3a8a2341cdd7.jpg': [[345,850,665,988]],
  '119c58300d2a6cba44ce.jpg': [[356,850,654,988]],
  'e183ac7af5e55dc95d47.jpg': [[319,850,681,988]],
  '2b837a2451bff5bd2cbf.jpg': [[323,897,677,965]],
  '55d49abf1f44bd4cce24.jpg': [[244,897,756,965]],
  '93370b86b272755824f0.jpg': [[244,897,756,965]]
};

// Apply the mosaic before object-fit cropping so each layout keeps the same framing.
function localizeStill(img) {
  const regions = subtitleRegions[new URL(img.src).pathname.split('/').pop()];
  // The viewer reuses its image as readers step through the scenes.
  img.onload = null;
  if (img.nextElementSibling?.matches('canvas.still-image')) img.nextElementSibling.remove();
  img.style.display = '';
  img.style.visibility = regions ? 'hidden' : '';
  if (!regions) return;

  function render() {
    const canvas = document.createElement('canvas');
    canvas.className = 'still-image';
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    if (img.alt) {
      canvas.setAttribute('role', 'img');
      canvas.setAttribute('aria-label', img.alt);
    } else {
      canvas.setAttribute('aria-hidden', 'true');
    }
    const ctx = canvas.getContext('2d');
    ctx.drawImage(img, 0, 0);
    ctx.imageSmoothingEnabled = false;
    const block = canvas.height / 40;
    const grid = document.createElement('canvas');
    for (const box of regions) {
      const [x, y, right, bottom] = box.map((v, i) =>
        Math.round(v * (i % 2 ? canvas.height : canvas.width) / 1000));
      const w = right - x, h = bottom - y;
      grid.width = Math.max(1, Math.round(w / block));
      grid.height = Math.max(1, Math.round(h / block));
      const small = grid.getContext('2d');
      small.imageSmoothingQuality = 'high';
      small.drawImage(img, x, y, w, h, 0, 0, grid.width, grid.height);
      ctx.drawImage(grid, x, y, w, h);
    }
    img.style.display = 'none';
    img.after(canvas);
    img.onload = null;
  }
  if (img.complete && img.naturalWidth) render();
  else img.onload = render;
}

if (document.documentElement.lang === 'en') {
  document.querySelectorAll('.photo img').forEach(localizeStill);
}
