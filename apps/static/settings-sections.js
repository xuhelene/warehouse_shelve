document.querySelectorAll('[data-section]').forEach(button => {
  button.onclick = () => {
    document.querySelectorAll('[data-section]').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
    for (const section of ['business', 'algorithm', 'turnover', 'locations', 'owners']) {
      const panel = document.getElementById(section + '-settings');
      panel.hidden = button.dataset.section !== section;
    }
  };
});
