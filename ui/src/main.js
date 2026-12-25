import { mount } from 'svelte'
import App from './App.svelte'
import { initializeEmbeddedAuth } from './api.js'
import './style.css'
import './glass.css'

const target = document.getElementById('app')
if (window.parent === window) {
  mount(App, { target })
} else {
  document.documentElement.classList.add('embedded-vexora')
  // Do not render the API error/auth dialog before the parent handoff. A
  // framed VEXORA session is only initialized after the verified handshake.
  initializeEmbeddedAuth()
    .then(() => mount(App, { target }))
    .catch(() => {
      target.textContent = 'Не удалось подключить модуль VEXORA. Откройте его заново в NEXORA.'
    })
}
