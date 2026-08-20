import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `npm run dev` ile lokal geliştirirken (docker-compose dışında), frontend
// 5173 portunda, backend 8000 portunda çalışır. Aşağıdaki proxy sayesinde
// React kodu her zaman relative path (örn. fetch('/submit')) kullanabilir;
// prod'da bu işi Nginx yapar (bkz. frontend/nginx.conf), dev'de Vite yapar.
// Böylece kodda "ortama göre farklı URL" mantığı hiç gerekmiyor.
export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
    port: 5173,
    proxy: {
      "/submit": "http://localhost:8000",
      "/result": "http://localhost:8000",
      "/history": "http://localhost:8000",
      "/ws": {
        target: "ws://localhost:8000",
        ws: true,
      },
    },
  },
});
