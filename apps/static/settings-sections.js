document.querySelectorAll('[data-section]').forEach(button => {
  button.onclick = () => {
    document.querySelectorAll('[data-section]').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
    for (const section of ['business', 'algorithm', 'turnover', 'locations', 'owners', 'layout']) {
      const panel = document.getElementById(section + '-settings');
      panel.hidden = button.dataset.section !== section;
    }
  };
});
if(typeof window!=='undefined'&&window.location?.search&&new URLSearchParams(window.location.search).get('module')==='relocation'){
  document.querySelector('[data-section="algorithm"]')?.click();
}
