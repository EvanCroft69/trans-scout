// Minimal service worker: makes the app installable. Data always comes fresh from the PC.
self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => self.clients.claim());
self.addEventListener('fetch', () => {});
