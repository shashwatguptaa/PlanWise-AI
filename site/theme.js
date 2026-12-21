(() => {
  const system = window.matchMedia('(prefers-color-scheme: dark)')
  let choice = 'system'
  try {
    const saved = localStorage.getItem('planwise-theme')
    if (saved === 'dark' || saved === 'light') choice = saved
  } catch {} // Storage may be blocked in private browsing.

  function apply() {
    const device = system.matches ? 'dark' : 'light'
    document.documentElement.dataset.theme = choice === 'system' ? device : choice
  }

  apply()
  system.addEventListener('change', apply)
  document.addEventListener('DOMContentLoaded', () => {
    const picker = document.getElementById('theme')
    picker.value = choice
    picker.addEventListener('change', () => {
      choice = picker.value
      apply()
      try { localStorage.setItem('planwise-theme', choice) } catch {}
    })
  })
})()
