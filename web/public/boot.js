// Before the first paint: the start-up logo of the space being opened (app/spa-loading-template.html) and the
// account's "Reduce motion" choice remembered on this device. A file, not inline code: the CSP allows 'self' only.
;(function () {
  var d = document.documentElement
  var p = location.pathname
  d.setAttribute('data-boot-space', /^\/lens(\/|$)/.test(p) ? 'lens' : /^\/drive(\/|$)/.test(p) ? 'drive' : 'cloudy')
  try {
    if (localStorage.getItem('cloudy-reduce-motion') === '1') d.classList.add('reduce-motion')
  } catch (e) {}
})()
