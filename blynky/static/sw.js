/* Service worker for Web Push notifications (VAPID). */

self.addEventListener("push", (event) => {
  if (!event.data) return;
  let data = {};
  try {
    data = event.data.json();
  } catch {
    data = { title: "Blynky", body: event.data.text() };
  }
  const title = data.title || "Blynky";
  const options = {
    body: data.body || "Motion detected.",
    tag: data.tag || undefined,
    icon: data.icon || "/static/icon-192.png",
    silent: Boolean(data.silent),
    data: { url: data.url || "/" },
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = (event.notification.data && event.notification.data.url) || "/";
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
      for (const client of clients) {
        if ("focus" in client) {
          client.focus();
          if ("navigate" in client && target !== "/") {
            return client.navigate(target);
          }
          return client;
        }
      }
      if (self.clients.openWindow) {
        return self.clients.openWindow(target);
      }
      return undefined;
    })
  );
});
