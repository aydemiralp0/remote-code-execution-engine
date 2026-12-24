import { useEffect, useRef, useState, useCallback } from "react";
import Editor from "@monaco-editor/react";

const LANGUAGES = [
  { id: "python", label: "Python", monacoId: "python", template: "print('Merhaba, Sandbox!')" },
  { id: "c", label: "C", monacoId: "c", template: '#include <stdio.h>\n\nint main() {\n    printf("Merhaba, Sandbox!\\n");\n    return 0;\n}' },
  { id: "cpp", label: "C++", monacoId: "cpp", template: '#include <iostream>\n\nint main() {\n    std::cout << "Merhaba, Sandbox!" << std::endl;\n    return 0;\n}' },
  {
    id: "java",
    label: "Java",
    monacoId: "java",
    // NOT: Sandbox, kodu her zaman Main.java olarak kaydediyor (javac'ın
    // şartı: dosya adı, public sınıfın adıyla eşleşmeli). Bu yüzden burada
    // kullanıcıya gösterilen şablon de sınıfı "Main" olarak adlandırıyor —
    // farklı bir sınıf adı kullanılırsa derleme hatası alınır.
    template:
      'public class Main {\n    public static void main(String[] args) {\n        System.out.println("Merhaba, Sandbox!");\n    }\n}',
  },
  {
    id: "javascript",
    label: "JavaScript",
    monacoId: "javascript",
    template: "console.log('Merhaba, Sandbox!')",
  },
  {
    id: "php",
    label: "PHP",
    monacoId: "php",
    // NOT: Sandbox `php -r` modunu kullanıyor, bu yüzden <?php etiketi
    // gerekmiyor (backend zaten varsa temizliyor, ama şablon en doğal
    // — etiketsiz — halini gösteriyor).
    template: 'echo "Merhaba, Sandbox!";',
  },
  {
    id: "go",
    label: "Go",
    monacoId: "go",
    template:
      'package main\n\nimport "fmt"\n\nfunc main() {\n    fmt.Println("Merhaba, Sandbox!")\n}',
  },
];

// Backend'in enum değerlerini arayüzdeki durum sınıflarına eşliyoruz.
const STATUS_MAP = {
  PENDING: { label: "Bekliyor", tone: "pending" },
  PROCESSING: { label: "İşleniyor", tone: "processing" },
  SUCCESS: { label: "Başarılı", tone: "success" },
  COMPILE_OR_RUNTIME_ERROR: { label: "Hata", tone: "error" },
  TIMEOUT: { label: "Zaman Aşımı", tone: "error" },
  UNSUPPORTED_LANGUAGE: { label: "Desteklenmeyen Dil", tone: "error" },
  SYSTEM_ERROR: { label: "Sistem Hatası", tone: "error" },
};

function panelStateClass(statusCode) {
  if (!statusCode) return "";
  const tone = STATUS_MAP[statusCode]?.tone;
  if (tone === "processing" || tone === "pending") return "state-processing";
  if (tone === "success") return "state-success";
  if (tone === "error") return "state-error";
  return "";
}

function wsUrlFor(taskId) {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}/ws/${taskId}`;
}

function formatRelativeTime(isoString) {
  const diffMs = Date.now() - new Date(isoString).getTime();
  const diffSec = Math.max(0, Math.floor(diffMs / 1000));
  if (diffSec < 60) return `${diffSec}sn önce`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}dk önce`;
  const diffHour = Math.floor(diffMin / 60);
  return `${diffHour}sa önce`;
}

const API_KEY_STORAGE = "sandbox_api_key";

function loadStoredApiKey() {
  try {
    return localStorage.getItem(API_KEY_STORAGE) || "";
  } catch {
    return "";
  }
}

export default function App() {
  const [language, setLanguage] = useState(LANGUAGES[0]);
  const [code, setCode] = useState(LANGUAGES[0].template);
  const [taskId, setTaskId] = useState(null);
  const [statusCode, setStatusCode] = useState(null); // PENDING / PROCESSING / SUCCESS / ...
  const [output, setOutput] = useState(null);
  const [history, setHistory] = useState([]);
  const [historyNote, setHistoryNote] = useState(""); // geçmiş boşsa gösterilecek açıklama
  const [elapsedMs, setElapsedMs] = useState(0);
  const [apiKey, setApiKey] = useState(loadStoredApiKey);

  const wsRef = useRef(null);
  const timerRef = useRef(null);
  const startTimeRef = useRef(null);
  const runRef = useRef(null);
  const apiKeyRef = useRef("");
  const viewRef = useRef(null); // geçmişten açılmış olan kaydın id'si

  const isRunning = statusCode === "PENDING" || statusCode === "PROCESSING";

  // WebSocket geri çağrıları render'dan bağımsız çalıştığı için güncel anahtarı ref'ten okur.
  const trimmedKey = apiKey.trim();
  apiKeyRef.current = trimmedKey;

  const loadHistory = useCallback(() => {
    const key = apiKeyRef.current;
    if (!key) {
      setHistory([]);
      setHistoryNote("Geçmişinizi görmek için API anahtarınızı girin.");
      return;
    }
    fetch("/history?limit=15", { headers: { "X-API-Key": key } })
      .then((r) => {
        if (r.status === 401) return [[], "API anahtarı geçersiz veya iptal edilmiş."];
        if (!r.ok) throw new Error();
        return r.json().then((items) => [items, "Henüz gönderim yok — ilk kodunuzu çalıştırın."]);
      })
      .then(([items, note]) => {
        // Bu arada anahtar değiştiyse eski anahtarın yanıtını gösterme.
        if (apiKeyRef.current !== key) return;
        setHistory(items);
        setHistoryNote(note);
      })
      .catch(() => {
        /* geçmiş yüklenemezse arayüzü bloklamaya değmez, sessizce geç */
      });
  }, []);

  // Anahtar yazılırken her tuşta istek atmamak için kısa bir gecikme.
  useEffect(() => {
    const timer = setTimeout(loadHistory, 400);
    return () => clearTimeout(timer);
  }, [trimmedKey, loadHistory]);

  // Elapsed süre sayacı — sadece çalışırken işliyor.
  useEffect(() => {
    if (isRunning) {
      startTimeRef.current = Date.now();
      timerRef.current = setInterval(() => {
        setElapsedMs(Date.now() - startTimeRef.current);
      }, 100);
    } else {
      clearInterval(timerRef.current);
    }
    return () => clearInterval(timerRef.current);
  }, [isRunning]);

  useEffect(() => {
    return () => {
      closeWebSocket();
    };
  }, []);

  function handleLanguageChange(lang) {
    setLanguage(lang);
    setCode(lang.template);
  }
  function handleApiKeyChange(value) {
    setApiKey(value);
    try {
      localStorage.setItem(API_KEY_STORAGE, value);
    } catch {
      /* localStorage kapalıysa (gizli mod vb.) anahtar sadece bu oturumda kalır */
    }
  }
  function handleRun() {
    if (isRunning) return;
    if (!trimmedKey) {
      setStatusCode("SYSTEM_ERROR");
      setOutput("Çalıştırmak için bir API anahtarı girin.");
      return;
    }
    closeWebSocket();
    viewRef.current = null;
    setStatusCode("PENDING");
    setOutput(null);
    setTaskId(null);
    setElapsedMs(0);

    fetch("/submit", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-API-Key": trimmedKey },
      body: JSON.stringify({ language: language.id, code }),
    })
      .then((r) => {
        if (!r.ok) return r.json().then((body) => Promise.reject(body.detail || "Gönderim başarısız."));
        return r.json();
      })
      .then(({ task_id }) => {
        setTaskId(task_id);
        connectWebSocket(task_id);
      })
      .catch((err) => {
        setStatusCode("SYSTEM_ERROR");
        setOutput(typeof err === "string" ? err : "Sunucuya bağlanılamadı.");
      });
  }

  function closeWebSocket() {
    const ws = wsRef.current;
    // Önce ref'i boşalt: eski bağlantının geç gelen olayları yok sayılsın.
    wsRef.current = null;
    ws?.close();
  }

  function connectWebSocket(id) {
    closeWebSocket();
    const ws = new WebSocket(wsUrlFor(id));
    wsRef.current = ws;
    let finished = false;

    // Tarayıcı WebSocket'e başlık ekleyemiyor; sunucu anahtarı ilk mesajda bekliyor.
    ws.onopen = () => ws.send(JSON.stringify({ api_key: apiKeyRef.current }));

    ws.onmessage = (event) => {
      if (wsRef.current !== ws) return;
      const data = JSON.parse(event.data);
      if (data.error) {
        finished = true;
        setStatusCode("SYSTEM_ERROR");
        setOutput(data.error);
        return;
      }
      setStatusCode(data.status_code);
      setOutput(data.output);

      const terminal = data.status_code !== "PENDING" && data.status_code !== "PROCESSING";
      if (terminal) {
        finished = true;
        loadHistory();
      }
    };

    // onclose, hata durumunda da (onerror'dan sonra) tetiklenir. Nihai sonuç
    // gelmeden bağlantı koparsa arayüz "çalışıyor" durumunda kilitli kalmasın.
    ws.onclose = () => {
      if (wsRef.current !== ws) return;
      wsRef.current = null;
      if (!finished) {
        setStatusCode("SYSTEM_ERROR");
        setOutput("Sonuç alınamadan bağlantı koptu. Geçmişten tekrar açabilirsiniz.");
      }
    };
  }

  function handleHistoryClick(item) {
    closeWebSocket();
    viewRef.current = item.task_id;
    setTaskId(item.task_id);
    setStatusCode(item.status_code);
    setOutput(null);

    // Bitmemiş (ya da listede eski görünen) kayıtları canlı takip et; aksi
    // halde durum hiç güncellenmez ve "Çalıştır" düğmesi kilitli kalır.
    if (item.status_code === "PENDING" || item.status_code === "PROCESSING") {
      setElapsedMs(0);
      connectWebSocket(item.task_id);
      return;
    }

    fetch(`/result/${item.task_id}`, { headers: { "X-API-Key": trimmedKey } })
      .then((r) => {
        if (!r.ok) throw new Error();
        return r.json();
      })
      .then((data) => data.output)
      .catch(() => "Sonuç yüklenemedi.")
      .then((text) => {
        // Bu arada başka bir kayıt açıldıysa geç gelen yanıtı yok say.
        if (viewRef.current === item.task_id) setOutput(text);
      });
  }
  runRef.current = handleRun;

  function handleEditorMount(editor, monaco) {
    editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.Enter, () => {
      runRef.current?.();
    });
  }
  const statusInfo = statusCode ? STATUS_MAP[statusCode] : null;

  return (
    <div className="app-shell">
      <header className="header">
        <span className="eyebrow">Kalıcı Hafızalı İzole Çalıştırma Motoru</span>
        <h1 className="title">Sandbox Runner</h1>
        <p className="subtitle">
          Kodunuz ağ erişimi olmayan, salt-okunur dosya sistemine sahip, kaynak
          sınırlı bir Docker konteynerinde izole şekilde çalıştırılır.
        </p>
      </header>

      <div className="history-rail">
        {history.length === 0 && <span className="history-empty">{historyNote}</span>}
        {history.map((item) => {
          const tone = STATUS_MAP[item.status_code]?.tone || "idle";
          return (
            <button key={item.task_id} className="history-chip" onClick={() => handleHistoryClick(item)}>
              <span className={`dot`} style={{ background: `var(--${toneToColorVar(tone)})` }} />
              {item.language} · {formatRelativeTime(item.created_at)}
            </button>
          );
        })}
      </div>

      <div className="main-grid">
        <section className="panel">
          <div className="panel-header">
            <span className="panel-title">Kod Editörü</span>
            <div className="lang-select">
              {LANGUAGES.map((lang) => (
                <button
                  key={lang.id}
                  className={`lang-pill ${language.id === lang.id ? "active" : ""}`}
                  onClick={() => handleLanguageChange(lang)}
                  disabled={isRunning}
                >
                  {lang.label}
                </button>
              ))}
            </div>
          </div>

          <div className="editor-wrap">
            <Editor
              height="100%"
              language={language.monacoId}
              value={code}
              onChange={(value) => setCode(value ?? "")}
              onMount={handleEditorMount}
              theme="vs-dark"
              options={{
                fontFamily: "JetBrains Mono, monospace",
                fontSize: 13,
                minimap: { enabled: false },
                scrollBeyondLastLine: false,
                padding: { top: 14 },
              }}
            />
          </div>

          <div className="run-bar">
            <span className="run-hint">
              {isRunning ? "Konteyner içinde çalışıyor…" : "Ctrl/Cmd+Enter ile de çalıştırabilirsiniz"}
            </span>
                        <input
              type="password"
              className="api-key-input"
              placeholder="API anahtarı (sk_...)"
              value={apiKey}
              onChange={(e) => handleApiKeyChange(e.target.value)}
              autoComplete="off"
              spellCheck={false}
            />
            <button className="run-button" onClick={handleRun} disabled={isRunning}>
              {isRunning ? "Çalışıyor…" : "▶ Çalıştır"}
            </button>
          </div>
        </section>

        <section className={`panel containment-panel ${panelStateClass(statusCode)}`}>
          <div className="panel-header">
            <span className="panel-title">İzolasyon Paneli</span>
            <div className="status-row">
              {statusInfo && <span className={`status-badge ${statusInfo.tone}`}>{statusInfo.label}</span>}
              {!statusInfo && <span className="status-badge idle">Hazır</span>}
              {isRunning && <span className="elapsed">{(elapsedMs / 1000).toFixed(1)}sn</span>}
            </div>
          </div>

          <pre className={`output-area ${output ? "" : "empty"} ${statusInfo?.tone === "error" ? "error-text" : ""}`}>
            {output ?? "Çıktı burada görünecek. Sağdaki panel, kodunuzun çalıştığı izole konteynerin durumunu gösterir."}
          </pre>
        </section>
      </div>
    </div>
  );
}

function toneToColorVar(tone) {
  switch (tone) {
    case "success":
      return "containment-cyan";
    case "error":
      return "alert-red";
    case "processing":
    case "pending":
      return "hazard-amber";
    default:
      return "text-faint";
  }
}
