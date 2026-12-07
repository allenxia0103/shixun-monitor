(() => {
  const page = document.body.dataset.page || "";

  const levelLabels = {
    1: "一般",
    2: "重要",
    3: "紧急",
  };

  const typeLabels = {
    crowd: "人员聚集",
    intrusion: "区域入侵",
    other: "其他",
    plate: "车牌识别",
    speed: "超速检测",
    flow: "流量统计",
    parking: "违停检测",
    fire: "火灾检测",
    smoke: "烟雾检测",
    temperature: "温度异常",
    entry: "入场统计",
    exit: "离场统计",
    fall: "人员摔倒",
    face: "人脸识别",
  };

  const statusLabels = {
    online: "在线",
    stale: "延迟",
    offline: "离线",
    fault: "故障",
  };

  const players = new Map();
  const pageState = {
    alerts: 1,
    alertCurrentIds: [],
    snapshots: 1,
    recordings: 1,
    devicesPage: 1,
    devicesItems: [],
    devicesSelectedId: "",
    devicesPreviewUrl: "",
  };
  let devicesAutoRefreshTimer = null;
  let droneTelemetryTimer = null;
  let droneAlertsTimer = null;
  let dronePlaybackTimer = null;
  let droneStreamStatsTimer = null;
  let droneVideoAiTimer = null;
  let droneVideoAiRefreshTimer = null;
  let droneLiveEventSource = null;
  let droneLiveSocket = null;
  let trafficLiveTimer = null;
  let personnelLiveTimer = null;

  const pad = (value) => String(value).padStart(2, "0");

  const formatConfidence = (value) => {
    if (value === null || value === undefined || value === "") return "--";
    const num = Number(value);
    if (Number.isNaN(num)) return String(value);
    const pct = Math.round(num * 100);
    return `${pct}%`;
  };

  const formatTime = (isoString) => {
    if (!isoString) return "--";
    let normalized = isoString;
    // If no timezone info, treat as UTC then convert to local
    if (!/[zZ]|[+-]\d{2}:?\d{2}$/.test(isoString)) {
      if (isoString.includes(" ")) {
        normalized = isoString.replace(" ", "T") + "Z";
      } else if (isoString.includes("T")) {
        normalized = isoString + "Z";
      }
    }
    const date = new Date(normalized);
    if (Number.isNaN(date.getTime())) return isoString;
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(
      date.getHours()
    )}:${pad(date.getMinutes())}`;
  };

  const formatTimeLocal = (value) => {
    if (!value) return "--";
    if (typeof value === "string" && /^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(value)) {
      return value.slice(0, 16);
    }
    return formatTime(value);
  };

  const escapeHtml = (value) =>
    String(value ?? "").replace(/[&<>"']/g, (ch) => {
      const map = {
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      };
      return map[ch] || ch;
    });

  const safeText = (value, fallback = "--") => {
    const text = String(value ?? "").trim();
    return text ? escapeHtml(text) : fallback;
  };

  const waitMs = (ms) =>
    new Promise((resolve) => {
      window.setTimeout(resolve, ms);
    });

  const tryPromoteAmapGlobal = () => {
    const candidates = [];
    if (window.AMap && typeof window.AMap === "object") {
      candidates.push(window.AMap);
    }
    const moduleExports =
      window.module && window.module.exports && typeof window.module.exports === "object"
        ? window.module.exports
        : null;
    if (moduleExports) {
      candidates.push(moduleExports);
    }
    const exportsObj = window.exports && typeof window.exports === "object" ? window.exports : null;
    if (exportsObj) {
      candidates.push(exportsObj);
    }

    for (const candidate of candidates) {
      if (!candidate || typeof candidate.Map !== "function") continue;
      if (window.AMap !== candidate) {
        window.AMap = candidate;
        console.warn("[AMap] Promoted runtime from non-window global candidate.");
      }
      return true;
    }
    return Boolean(window.AMap && typeof window.AMap.Map === "function");
  };

  const waitForAmapGlobal = async (timeoutMs = 3200) => {
    const startedAt = Date.now();
    while (Date.now() - startedAt <= timeoutMs) {
      if (tryPromoteAmapGlobal()) {
        return true;
      }
      await waitMs(120);
    }
    return tryPromoteAmapGlobal();
  };

  const ensureAmapRuntime = async ({ amapKey = "", amapSecurityJsCode = "", plugins = [] } = {}) => {
    const key = String(amapKey || "").trim();
    if (!key || key === "YOUR_AMAP_KEY") return false;

    if (await waitForAmapGlobal(500)) return true;

    const securityCode = String(amapSecurityJsCode || "").trim();
    if (securityCode) {
      const currentConfig = window._AMapSecurityConfig || {};
      window._AMapSecurityConfig = {
        ...currentConfig,
        securityJsCode: securityCode,
      };
    }

    const pluginList = Array.isArray(plugins)
      ? plugins
          .map((item) => String(item || "").trim())
          .filter(Boolean)
      : [];
    const pluginParam = pluginList.length ? `&plugin=${pluginList.join(",")}` : "";
    const buildSdkSrc = (version) => `/api/amap/js-sdk/?v=${encodeURIComponent(version)}${pluginParam}`;
    const isAmapSdkScriptSrc = (src) => {
      const text = String(src || "").trim();
      if (!text) return false;
      return (
        text.includes("webapi.amap.com/maps") ||
        text.includes("/api/amap/js-sdk/") ||
        text.includes("/api/amap/js-sdk?")
      );
    };
    const sdkCandidates = [
      { label: "v2.0", src: buildSdkSrc("2.0") },
      { label: "v1.4.15", src: buildSdkSrc("1.4.15") },
    ];

    const loadAmapScript = (src, { timeoutMs = 20000, callbackName = "" } = {}) =>
      new Promise((resolve) => {
        const script = document.createElement("script");
        let settled = false;
        let callbackFired = false;
        const normalizedTimeout = Math.max(4000, Number(timeoutMs) || 20000);
        const cleanup = () => {
          script.onerror = null;
          script.onload = null;
          if (callbackName && Object.prototype.hasOwnProperty.call(window, callbackName)) {
            try {
              delete window[callbackName];
            } catch (error) {
              window[callbackName] = undefined;
            }
          }
        };
        const finish = (ok) => {
          if (settled) return;
          settled = true;
          window.clearTimeout(timer);
          cleanup();
          resolve(Boolean(ok));
        };
        const timer = window.setTimeout(() => {
          console.warn("[AMap] SDK load timeout:", src);
          finish(false);
        }, normalizedTimeout);

        if (callbackName) {
          window[callbackName] = async () => {
            callbackFired = true;
            const readyFromCallback = await waitForAmapGlobal(10000);
            if (readyFromCallback) {
              finish(true);
            }
          };
        }

        script.src = src;
        script.async = true;
        script.dataset.amapDynamic = "1";
        script.onload = async () => {
          const ready = await waitForAmapGlobal(7000);
          if (ready) {
            finish(true);
            return;
          }
          // Some loads fire onload before callback; keep waiting until timeout.
          if (callbackName && !callbackFired) return;
          finish(false);
        };
        script.onerror = () => {
          console.warn("[AMap] SDK load error:", src);
          finish(false);
        };
        document.head.appendChild(script);
      });

    const amapScripts = Array.from(document.querySelectorAll("script")).filter((el) =>
      isAmapSdkScriptSrc(el.getAttribute("src") || "")
    );

    if (amapScripts.length) {
      // Template may already inject AMap SDK; wait longer to avoid false fallbacks
      // on slow networks.
      const readyWithExistingScript = await waitForAmapGlobal(12000);
      if (readyWithExistingScript) return true;
      console.warn("[AMap] Existing SDK tag found but runtime not ready, retrying with reinjection.");
    }

    const cleanupDynamicAmapScripts = () => {
      Array.from(document.querySelectorAll('script[data-amap-dynamic="1"]')).forEach((el) => {
        if (el && el.parentNode) {
          el.parentNode.removeChild(el);
        }
      });
    };

    let loadedByCandidate = "";
    for (const candidate of sdkCandidates) {
      cleanupDynamicAmapScripts();
      const callbackName = `__amapReady_${candidate.label.replace(/[^\w]+/g, "_")}_${Date.now()}_${Math.floor(
        Math.random() * 100000
      )}`;
      const callbackSrc = `${candidate.src}&callback=${encodeURIComponent(callbackName)}`;
      const loadedWithCallback = await loadAmapScript(callbackSrc, {
        timeoutMs: 22000,
        callbackName,
      });
      if (!loadedWithCallback) {
        const loadedPlain = await loadAmapScript(candidate.src, { timeoutMs: 22000 });
        if (!loadedPlain) {
          console.warn(`[AMap] Candidate ${candidate.label} failed, trying next.`);
          continue;
        }
      }
      const readyByCandidate = await waitForAmapGlobal(9000);
      if (readyByCandidate) {
        loadedByCandidate = candidate.label;
        break;
      }
      console.warn(`[AMap] Candidate ${candidate.label} loaded but runtime unresolved, trying next.`);
    }

    const ready = Boolean(loadedByCandidate);
    if (ready) {
      console.warn(`[AMap] Runtime ready with ${loadedByCandidate}.`);
      return true;
    }
    if (!ready) {
      const amapScriptsDebug = Array.from(document.querySelectorAll("script"))
        .map((el) => String(el.getAttribute("src") || "").trim())
        .filter((src) => isAmapSdkScriptSrc(src));
      console.warn("[AMap] Runtime unresolved after script load.", {
        hasWindowAmap: Boolean(window.AMap),
        hasWindowAmapMap: Boolean(window.AMap && typeof window.AMap.Map === "function"),
        hasModuleExportsMap: Boolean(
          window.module &&
            window.module.exports &&
            typeof window.module.exports === "object" &&
            typeof window.module.exports.Map === "function"
        ),
        hasExportsMap: Boolean(
          window.exports && typeof window.exports === "object" && typeof window.exports.Map === "function"
        ),
        amapScriptCount: amapScriptsDebug.length,
        amapScripts: amapScriptsDebug,
      });
    }
    return false;
  };

  const waitForAmapDomReady = async (mapEl, timeoutMs = 5200) => {
    const container = mapEl instanceof HTMLElement ? mapEl : null;
    if (!container) return false;
    const startedAt = Date.now();
    while (Date.now() - startedAt <= timeoutMs) {
      const hasAmapDom =
        container.querySelector(".amap-maps") ||
        container.querySelector(".amap-layers") ||
        container.querySelector(".amap-layer") ||
        container.querySelector(".amap-logo") ||
        container.querySelector("canvas");
      if (hasAmapDom) return true;
      await waitMs(120);
    }
    return false;
  };

  const ensureLeafletRuntime = async () => {
    if (window.L && typeof window.L.map === "function") {
      return true;
    }

    const ensureCss = () =>
      new Promise((resolve) => {
        const href = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
        const existing = Array.from(document.querySelectorAll('link[rel="stylesheet"]')).find(
          (el) => String(el.getAttribute("href") || "").includes("leaflet")
        );
        if (existing) {
          resolve(true);
          return;
        }
        const link = document.createElement("link");
        link.rel = "stylesheet";
        link.href = href;
        link.crossOrigin = "";
        link.onload = () => resolve(true);
        link.onerror = () => resolve(false);
        document.head.appendChild(link);
      });

    const ensureScript = () =>
      new Promise((resolve) => {
        if (window.L && typeof window.L.map === "function") {
          resolve(true);
          return;
        }
        const src = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
        const existing = Array.from(document.querySelectorAll("script")).find((el) =>
          String(el.getAttribute("src") || "").includes("leaflet")
        );
        if (existing) {
          const waitStart = Date.now();
          const timer = window.setInterval(() => {
            if (window.L && typeof window.L.map === "function") {
              window.clearInterval(timer);
              resolve(true);
              return;
            }
            if (Date.now() - waitStart > 5000) {
              window.clearInterval(timer);
              resolve(false);
            }
          }, 120);
          return;
        }
        const script = document.createElement("script");
        script.src = src;
        script.async = true;
        script.onload = () => resolve(true);
        script.onerror = () => resolve(false);
        document.head.appendChild(script);
      });

    const cssOk = await ensureCss();
    const scriptOk = await ensureScript();
    return Boolean(cssOk && scriptOk && window.L && typeof window.L.map === "function");
  };

  const createGaodeLeafletTileLayer = () => {
    if (!window.L || typeof window.L.tileLayer !== "function") return null;
    return window.L.tileLayer(
      "https://webrd0{s}.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}",
      {
        maxZoom: 19,
        subdomains: ["1", "2", "3", "4"],
        attribution: "&copy; 高德地图",
      }
    );
  };

  const createLeafletAmapShim = () => {
    if (!window.L || typeof window.L.map !== "function") {
      return null;
    }

    const toLatLng = (input) => {
      if (Array.isArray(input) && input.length >= 2) {
        const lng = Number(input[0]);
        const lat = Number(input[1]);
        if (Number.isFinite(lng) && Number.isFinite(lat)) return [lat, lng];
        return null;
      }
      if (input && typeof input === "object") {
        const lng = Number(input.lng ?? input.longitude);
        const lat = Number(input.lat ?? input.latitude);
        if (Number.isFinite(lng) && Number.isFinite(lat)) return [lat, lng];
      }
      return null;
    };

    const fromLatLng = (latlng) => {
      if (!latlng) return { lng: 0, lat: 0 };
      return { lng: Number(latlng.lng), lat: Number(latlng.lat) };
    };

    class LeafletMapWrapper {
      constructor(container, options = {}) {
        this._container = typeof container === "string" ? document.getElementById(container) : container;
        if (!this._container) {
          throw new Error("map container not found");
        }
        this._container.classList.add("gis-fallback-host");
        this._baseLayer = null;
        const center = toLatLng(options.center) || [39.90923, 116.397428];
        const zoom = Number.isFinite(Number(options.zoom)) ? Number(options.zoom) : 13;
        this._map = window.L.map(this._container, {
          zoomControl: true,
          minZoom: 3,
        }).setView(center, zoom);
        this._baseLayer = createGaodeLeafletTileLayer();
        if (this._baseLayer) {
          this._baseLayer.addTo(this._map);
        }
      }

      on(eventName, handler) {
        if (!this._map || typeof handler !== "function") return;
        if (eventName === "click") {
          this._map.on("click", (event) => {
            handler({ lnglat: { lng: event.latlng.lng, lat: event.latlng.lat } });
          });
          return;
        }
        this._map.on(eventName, handler);
      }

      add(items) {
        const list = Array.isArray(items) ? items : [items];
        list.forEach((item) => {
          if (item && typeof item.setMap === "function") {
            item.setMap(this);
          }
        });
      }

      remove(items) {
        const list = Array.isArray(items) ? items : [items];
        list.forEach((item) => {
          if (item && typeof item.setMap === "function") {
            item.setMap(null);
          }
        });
      }

      setZoomAndCenter(zoom, position) {
        const target = toLatLng(position);
        if (!target) return;
        this._map.setView(target, Number.isFinite(Number(zoom)) ? Number(zoom) : this._map.getZoom());
      }

      setZoom(zoom) {
        if (!Number.isFinite(Number(zoom))) return;
        this._map.setZoom(Number(zoom));
      }

      getZoom() {
        return this._map.getZoom();
      }

      setCenter(position) {
        const target = toLatLng(position);
        if (!target) return;
        this._map.panTo(target);
      }

      panTo(position) {
        this.setCenter(position);
      }

      getCenter() {
        return fromLatLng(this._map.getCenter());
      }

      setFitView(overlays) {
        const list = Array.isArray(overlays) ? overlays : [];
        const points = [];
        list.forEach((item) => {
          if (!item || typeof item._collectLatLngs !== "function") return;
          item._collectLatLngs().forEach((latlng) => points.push(latlng));
        });
        if (!points.length) return;
        this._map.fitBounds(window.L.latLngBounds(points), { padding: [24, 24] });
      }

      addLayer(layer) {
        if (layer && typeof layer.setMap === "function") {
          layer.setMap(this);
        }
      }

      removeLayer(layer) {
        if (layer && typeof layer.setMap === "function") {
          layer.setMap(null);
        }
      }

      setLayers(layers) {
        if (this._baseLayer) {
          try {
            this._map.removeLayer(this._baseLayer);
          } catch (error) {
            // ignore
          }
          this._baseLayer = null;
        }
        const firstLayer = Array.isArray(layers) && layers.length ? layers[0] : null;
        if (firstLayer && typeof firstLayer.setMap === "function") {
          firstLayer.setMap(this);
        } else {
          this._baseLayer = createGaodeLeafletTileLayer();
          if (this._baseLayer) {
            this._baseLayer.addTo(this._map);
          }
        }
      }

      setFeatures() {}

      destroy() {
        if (!this._map) return;
        this._map.remove();
        this._map = null;
      }
    }

    class BaseOverlay {
      constructor() {
        this._mapWrapper = null;
        this._layer = null;
        this._extData = {};
      }

      setMap(mapWrapper) {
        const targetMap = mapWrapper instanceof LeafletMapWrapper ? mapWrapper : null;
        if (this._layer && this._mapWrapper && this._mapWrapper._map) {
          try {
            this._mapWrapper._map.removeLayer(this._layer);
          } catch (error) {
            // ignore
          }
        }
        this._mapWrapper = targetMap;
        if (this._layer && this._mapWrapper && this._mapWrapper._map) {
          this._layer.addTo(this._mapWrapper._map);
        }
      }

      getMap() {
        return this._mapWrapper;
      }

      setExtData(data) {
        this._extData = data && typeof data === "object" ? { ...data } : {};
      }

      getExtData() {
        return this._extData || {};
      }

      on(eventName, handler) {
        if (!this._layer || typeof handler !== "function") return;
        if (eventName === "click") {
          this._layer.on("click", () => handler());
          return;
        }
        this._layer.on(eventName, handler);
      }

      _collectLatLngs() {
        if (!this._layer) return [];
        if (typeof this._layer.getLatLng === "function") {
          return [this._layer.getLatLng()];
        }
        if (typeof this._layer.getLatLngs === "function") {
          const raw = this._layer.getLatLngs();
          const flat = [];
          const walk = (node) => {
            if (!node) return;
            if (Array.isArray(node)) {
              node.forEach((item) => walk(item));
              return;
            }
            if (typeof node.lat === "number" && typeof node.lng === "number") {
              flat.push(node);
            }
          };
          walk(raw);
          return flat;
        }
        return [];
      }
    }

    class Marker extends BaseOverlay {
      constructor(options = {}) {
        super();
        const position = toLatLng(options.position) || [39.90923, 116.397428];
        this._layer = window.L.marker(position);
        this._labelMarker = null;
        if (options.map) this.setMap(options.map);
      }

      setPosition(position) {
        const latlng = toLatLng(position);
        if (!latlng || !this._layer) return;
        this._layer.setLatLng(latlng);
        if (this._labelMarker) {
          this._labelMarker.setLatLng(latlng);
        }
      }

      getPosition() {
        if (!this._layer) return { lng: 0, lat: 0 };
        return fromLatLng(this._layer.getLatLng());
      }

      setAnimation() {}

      setLabel(label) {
        if (!this._mapWrapper || !this._mapWrapper._map) return;
        if (this._labelMarker) {
          this._mapWrapper._map.removeLayer(this._labelMarker);
          this._labelMarker = null;
        }
        const content = String(label && label.content ? label.content : "").trim();
        if (!content) return;
        const latlng = this._layer.getLatLng();
        this._labelMarker = window.L.marker(latlng, {
          interactive: false,
          icon: window.L.divIcon({
            className: "map-label",
            html: content,
          }),
        });
        this._labelMarker.addTo(this._mapWrapper._map);
      }
    }

    class Polyline extends BaseOverlay {
      constructor(options = {}) {
        super();
        const path = Array.isArray(options.path) ? options.path : [];
        const latlngs = path.map((item) => toLatLng(item)).filter(Boolean);
        this._layer = window.L.polyline(latlngs, {
          color: options.strokeColor || "#14b8a6",
          weight: Number(options.strokeWeight || 3),
          opacity: Number(options.strokeOpacity || 0.9),
        });
        if (options.map) this.setMap(options.map);
      }

      setPath(path) {
        const latlngs = (Array.isArray(path) ? path : []).map((item) => toLatLng(item)).filter(Boolean);
        this._layer.setLatLngs(latlngs);
      }
    }

    class Polygon extends BaseOverlay {
      constructor(options = {}) {
        super();
        const path = Array.isArray(options.path) ? options.path : [];
        const latlngs = path.map((item) => toLatLng(item)).filter(Boolean);
        this._layer = window.L.polygon(latlngs, {
          color: options.strokeColor || "#ef4444",
          weight: Number(options.strokeWeight || 2),
          opacity: Number(options.strokeOpacity || 0.95),
          fillOpacity: Number(options.fillOpacity || 0.2),
        });
        if (options.map) this.setMap(options.map);
      }
    }

    class Circle extends BaseOverlay {
      constructor(options = {}) {
        super();
        const center = toLatLng(options.center) || [39.90923, 116.397428];
        this._layer = window.L.circle(center, {
          radius: Number(options.radius || 100),
          color: options.strokeColor || "#ef4444",
          weight: Number(options.strokeWeight || 2),
          opacity: Number(options.strokeOpacity || 0.95),
          fillOpacity: Number(options.fillOpacity || 0.12),
        });
        if (options.map) this.setMap(options.map);
      }
    }

    class CircleMarker extends BaseOverlay {
      constructor(options = {}) {
        super();
        const center = toLatLng(options.center) || [39.90923, 116.397428];
        this._layer = window.L.circleMarker(center, {
          radius: Number(options.radius || 8),
          color: options.strokeColor || options.color || "#2ec4b6",
          fillColor: options.fillColor || options.strokeColor || options.color || "#2ec4b6",
          fillOpacity: Number(options.fillOpacity || 0.8),
          weight: Number(options.strokeWeight || options.weight || 2),
        });
        if (options.map) this.setMap(options.map);
      }
    }

    class Text extends BaseOverlay {
      constructor(options = {}) {
        super();
        const center = toLatLng(options.position) || [39.90923, 116.397428];
        this._layer = window.L.marker(center, {
          interactive: false,
          icon: window.L.divIcon({
            className: "map-label",
            html: String(options.text || "").trim(),
          }),
        });
        if (options.map) this.setMap(options.map);
      }
    }

    class InfoWindow {
      constructor(options = {}) {
        this._content = "";
        this._offset = options.offset || { x: 0, y: 0 };
      }

      setContent(content) {
        this._content = String(content || "");
      }

      open(mapWrapper, position) {
        const targetMap = mapWrapper instanceof LeafletMapWrapper ? mapWrapper : null;
        if (!targetMap || !targetMap._map) return;
        const latlng = toLatLng(position);
        if (!latlng) return;
        window.L.popup({
          offset: window.L.point(Number(this._offset?.x || 0), Number(this._offset?.y || 0)),
        })
          .setLatLng(latlng)
          .setContent(this._content || "")
          .openOn(targetMap._map);
      }
    }

    class Pixel {
      constructor(x, y) {
        this.x = Number(x || 0);
        this.y = Number(y || 0);
      }
    }

    return {
      __leafletShim: true,
      Map: LeafletMapWrapper,
      Marker,
      Polyline,
      Polygon,
      Circle,
      CircleMarker,
      Text,
      InfoWindow,
      Pixel,
      Animation: { BOUNCE: "BOUNCE" },
    };
  };

  const getDeviceTaxonomyOptions = (devices, idKey, nameKey) => {
    const source = Array.isArray(devices) ? devices : [];
    const map = new Map();
    source.forEach((item) => {
      if (!item || typeof item !== "object") return;
      const rawId = item[idKey];
      if (rawId === null || rawId === undefined || rawId === "") return;
      const id = String(rawId).trim();
      if (!id) return;
      const label = String(item[nameKey] ?? "").trim() || id;
      if (!map.has(id)) {
        map.set(id, label);
      }
    });
    return Array.from(map.entries())
      .map(([id, name]) => ({ id, name }))
      .sort((a, b) =>
        String(a.name || "").localeCompare(String(b.name || ""), "zh-Hans-CN")
      );
  };

  const ensureOptionPresent = (options, id, name) => {
    const optionId = id === null || id === undefined ? "" : String(id).trim();
    const optionName = String(name || "").trim();
    const list = Array.isArray(options) ? [...options] : [];
    if (!optionId || !optionName) return list;
    if (list.some((item) => String(item.id || "").trim() === optionId)) {
      return list;
    }
    list.push({ id: optionId, name: optionName });
    list.sort((a, b) =>
      String(a.name || "").localeCompare(String(b.name || ""), "zh-Hans-CN")
    );
    return list;
  };

  const fillSelectFromOptions = (selectEl, options, emptyText, selectedValue) => {
    if (!selectEl) return;
    const normalizedSelected =
      selectedValue === null || selectedValue === undefined
        ? ""
        : String(selectedValue).trim();
    const list = Array.isArray(options) ? options : [];
    if (!list.length) {
      selectEl.innerHTML = `<option value="">${escapeHtml(emptyText || "暂无可选项")}</option>`;
      selectEl.value = "";
      return;
    }
    selectEl.innerHTML = list
      .map(
        (item) =>
          `<option value="${escapeHtml(item.id)}">${safeText(item.name, String(item.id || "--"))}</option>`
      )
      .join("");
    if (normalizedSelected) {
      selectEl.value = normalizedSelected;
    }
    if (!selectEl.value && list.length) {
      selectEl.selectedIndex = 0;
    }
  };

  const bindSelectVisibleLimit = (selectEl, maxVisible = 5) => {
    if (!selectEl || selectEl.multiple || selectEl.dataset.maxVisibleBound === "1") return;
    const collapsedSize = 1;
    const maxRows = Math.max(2, Number(maxVisible) || 5);
    const collapse = () => {
      selectEl.size = collapsedSize;
      selectEl.classList.remove("is-select-expanded");
    };
    const expand = () => {
      const optionCount = selectEl.options ? selectEl.options.length : 0;
      if (optionCount <= collapsedSize) {
        collapse();
        return;
      }
      selectEl.size = Math.min(maxRows, optionCount);
      selectEl.classList.add("is-select-expanded");
    };
    selectEl.dataset.maxVisibleBound = "1";
    collapse();
    selectEl.addEventListener("focus", expand);
    selectEl.addEventListener("mousedown", () => {
      window.setTimeout(() => {
        if (document.activeElement === selectEl) {
          expand();
        }
      }, 0);
    });
    selectEl.addEventListener("blur", collapse);
    selectEl.addEventListener("change", collapse);
    selectEl.addEventListener("keydown", (event) => {
      if (event.key === "Escape" || event.key === "Enter" || event.key === "Tab") {
        collapse();
      }
    });
  };

  const sanitizeStreamUrl = (value) => {
    const raw = String(value || "").trim();
    if (!raw) return "";
    const normalizeLoopbackOrigin = (parsedUrl) => {
      if (!parsedUrl) return "";
      const localHosts = new Set(["127.0.0.1", "localhost", "::1"]);
      const parsedHost = String(parsedUrl.hostname || "").toLowerCase();
      const currentHost = String(window.location.hostname || "").toLowerCase();
      if (!localHosts.has(parsedHost) || !localHosts.has(currentHost)) return "";
      const parsedPort =
        parsedUrl.port || (parsedUrl.protocol === "https:" ? "443" : parsedUrl.protocol === "http:" ? "80" : "");
      const currentPort =
        window.location.port ||
        (window.location.protocol === "https:" ? "443" : window.location.protocol === "http:" ? "80" : "");
      if (!parsedPort || !currentPort || parsedPort !== currentPort) return "";
      const path = `${parsedUrl.pathname || ""}${parsedUrl.search || ""}${parsedUrl.hash || ""}`;
      if (!path.startsWith("/")) return "";
      try {
        return new URL(path, window.location.origin).href;
      } catch (error) {
        return "";
      }
    };
    const normalizeLocalMediaPath = (input) => {
      const text = String(input || "").trim();
      if (!text) return "";
      const unix = text.replace(/\\/g, "/");
      const lower = unix.toLowerCase();
      const mediaIdx = lower.lastIndexOf("/media/");
      if (mediaIdx >= 0) {
        return unix.slice(mediaIdx);
      }
      const testIdx = lower.lastIndexOf("/test_videos/");
      if (testIdx >= 0) {
        return `/media${unix.slice(testIdx)}`;
      }
      if (lower.startsWith("media/")) {
        return `/${unix}`;
      }
      return "";
    };
    const localMediaPath = normalizeLocalMediaPath(raw);
    if (localMediaPath) {
      try {
        return new URL(localMediaPath, window.location.origin).href;
      } catch (error) {
        return "";
      }
    }
    try {
      const parsed = new URL(raw, window.location.origin);
      const protocol = parsed.protocol.toLowerCase();
      if (!["http:", "https:", "rtsp:", "rtmp:"].includes(protocol)) {
        const maybeMedia = normalizeLocalMediaPath(raw);
        if (!maybeMedia) return "";
        try {
          return new URL(maybeMedia, window.location.origin).href;
        } catch (innerError) {
          return "";
        }
      }
      if ((protocol === "http:" || protocol === "https:") && parsed.origin !== window.location.origin) {
        const localRewritten = normalizeLoopbackOrigin(parsed);
        if (localRewritten) return localRewritten;
      }
      return parsed.href;
    } catch (error) {
      const maybeMedia = normalizeLocalMediaPath(raw);
      if (!maybeMedia) return "";
      try {
        return new URL(maybeMedia, window.location.origin).href;
      } catch (innerError) {
        return "";
      }
    }
  };

  const renderMiniTrend = (container, points) => {
    if (!container) return;
    if (!points || !points.length) {
      container.innerHTML = '<div class="mini-trend-empty">暂无趋势数据</div>';
      return;
    }
    const maxCount = Math.max(...points.map((item) => item.count || 0), 1);
    container.innerHTML = points
      .map((point) => {
        const height = Math.max(8, Math.round(((point.count || 0) / maxCount) * 100));
        return `<div class="mini-trend-bar" style="height:${height}%;" data-count="${
          point.count || 0
        }" title="${point.label || ""}"></div>`;
      })
      .join("");
  };

  const apiFetch = async (url) => {
    const response = await fetch(url, {
      headers: { "X-Requested-With": "XMLHttpRequest" },
      credentials: "same-origin",
      cache: "no-store",
    });
    const text = await response.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (error) {
        console.error("API 返回非 JSON 数据:", text.slice(0, 200));
        throw error;
      }
    }
    if (!response.ok) {
      const message = data?.error || `请求失败: ${response.status}`;
      const error = new Error(message);
      error.data = data;
      throw error;
    }
    return data || {};
  };

  const getCookieValue = (name) => {
    const key = String(name || "").trim();
    if (!key || !document?.cookie) return "";
    const pairs = document.cookie.split(";");
    for (const raw of pairs) {
      const part = raw.trim();
      if (!part) continue;
      const idx = part.indexOf("=");
      const cookieName = idx >= 0 ? part.slice(0, idx).trim() : part;
      if (cookieName !== key) continue;
      const val = idx >= 0 ? part.slice(idx + 1) : "";
      try {
        return decodeURIComponent(val);
      } catch (_err) {
        return val;
      }
    }
    return "";
  };

  const requestJson = async (url, payload, method) => {
    const csrfToken = getCookieValue("csrftoken");
    const headers = {
      "Content-Type": "application/json",
      "X-Requested-With": "XMLHttpRequest",
    };
    if (csrfToken) headers["X-CSRFToken"] = csrfToken;
    const response = await fetch(url, {
      method: method || "POST",
      headers,
      credentials: "same-origin",
      body: JSON.stringify(payload || {}),
    });

    let data = null;
    try {
      data = await response.json();
    } catch (err) {
      data = null;
    }

    if (!response.ok) {
      const error = new Error(data?.error || `请求失败: ${response.status}`);
      error.data = data;
      throw error;
    }
    return data || {};
  };

  const postJson = async (url, payload) => {
    return requestJson(url, payload, "POST");
  };

  const putJson = async (url, payload) => requestJson(url, payload, "PUT");
  const deleteJson = async (url, payload) => requestJson(url, payload || {}, "DELETE");

  const showTip = (tipEl, text) => {
    if (!tipEl) return;
    tipEl.textContent = text;
    tipEl.style.display = "flex";
  };

  const hideTip = (tipEl) => {
    if (!tipEl) return;
    tipEl.style.display = "none";
  };

  const resetPlayer = (video, image) => {
    if (!video) return;
    const record = players.get(video);
    if (record) {
      if (record.type === "hls" && record.instance) {
        record.instance.destroy();
      }
      if (record.type === "flv" && record.instance) {
        record.instance.destroy();
      }
      players.delete(video);
    }
    video.pause();
    video.onerror = null;
    video.onended = null;
    video.removeAttribute("src");
    video.load();
    if (image) {
      if (image._retryTimer) {
        clearTimeout(image._retryTimer);
        image._retryTimer = null;
      }
      if (image._refreshTimer) {
        clearTimeout(image._refreshTimer);
        image._refreshTimer = null;
      }
      image.onload = null;
      image.onerror = null;
      image._streamUrl = "";
      image.removeAttribute("src");
      image.style.display = "none";
    }
  };

  const isCaptureSnapshot = (url) => {
    const lower = url.toLowerCase();
    return lower.includes("/capture") && !lower.includes("/stream");
  };

  const isMjpeg = (url) => {
    const lower = url.toLowerCase();
    return (
      lower.includes("/stream") ||
      lower.includes("/capture") ||
      lower.endsWith(".mjpeg") ||
      lower.endsWith(".mjpg")
    );
  };

  const buildStreamUrl = (url) => {
    if (!url) return url;
    const sep = url.includes("?") ? "&" : "?";
    return `${url}${sep}t=${Date.now()}`;
  };

  const shouldEnableImageCors = (url) => {
    if (!url) return false;
    try {
      const parsed = new URL(url, window.location.origin);
      return parsed.origin === window.location.origin;
    } catch (error) {
      return false;
    }
  };

  const startMjpeg = (image, url, tipEl) => {
    if (!image) {
      showTip(tipEl, "未找到图像流播放区域");
      return;
    }
    const captureMode = isCaptureSnapshot(url);
    const cooldownUntil = Number(localStorage.getItem("streamCooldownUntil") || 0);
    const now = Date.now();
    if (cooldownUntil && now < cooldownUntil) {
      const delay = cooldownUntil - now;
      showTip(tipEl, "正在释放上一次连接...");
      if (image._retryTimer) {
        clearTimeout(image._retryTimer);
      }
      image._retryTimer = setTimeout(() => {
        startMjpeg(image, url, tipEl);
      }, Math.max(300, delay));
      return;
    }
    image._streamUrl = url;
    const queueRefresh = (delay = 250) => {
      if (!captureMode || image._streamUrl !== url) return;
      if (image._refreshTimer) {
        clearTimeout(image._refreshTimer);
      }
      image._refreshTimer = setTimeout(() => {
        if (image._streamUrl !== url) return;
        start();
      }, Math.max(80, delay));
    };
    const start = () => {
      if (image._watchdog) {
        clearTimeout(image._watchdog);
      }
      if (shouldEnableImageCors(url)) {
        image.crossOrigin = "anonymous";
      } else {
        image.removeAttribute("crossorigin");
      }
      image.src = buildStreamUrl(url);
      if (!captureMode) {
        image._watchdog = setTimeout(() => {
          if (!image.naturalWidth) {
            image.src = "";
            start();
          }
        }, 4000);
      }
    };
    image.onload = () => {
      if (image._watchdog) {
        clearTimeout(image._watchdog);
        image._watchdog = null;
      }
      hideTip(tipEl);
      if (captureMode) {
        queueRefresh(180);
      }
    };
    image.onerror = () => {
      showTip(tipEl, "视频流连接中...");
      if (image._retryTimer) {
        clearTimeout(image._retryTimer);
      }
      image._retryTimer = setTimeout(start, captureMode ? 400 : 1200);
    };
    start();
    image.style.display = "block";
  };

  const loadStream = (video, image, url, tipEl) => {
    if (!video) return;
    resetPlayer(video, image);

    if (!url) {
      showTip(tipEl, "暂无可播放视频流");
      return;
    }

    hideTip(tipEl);
    const lower = url.toLowerCase();

    if (isMjpeg(url)) {
      video.style.display = "none";
      startMjpeg(image, url, tipEl);
      return;
    }
    video.style.display = "block";
    video.crossOrigin = "anonymous";
    video.autoplay = true;
    video.muted = true;
    video.playsInline = true;
    video.loop = true;
    video.preload = "auto";
    video.onended = () => {
      if (!video.loop) return;
      try {
        video.currentTime = 0;
      } catch (error) {
        console.debug(error);
      }
      video.play().catch(() => {});
    };
    if (image) {
      image.style.display = "none";
    }

    if (lower.includes(".m3u8")) {
      if (video.canPlayType("application/vnd.apple.mpegurl")) {
        video.src = url;
        video.load();
      } else if (window.Hls) {
        const hls = new window.Hls({
          enableWorker: true,
          lowLatencyMode: false,
        });
        hls.loadSource(url);
        hls.attachMedia(video);
        players.set(video, { type: "hls", instance: hls });
      } else {
        showTip(tipEl, "当前浏览器不支持该格式，请检查网络或播放器");
        return;
      }
    } else if (lower.includes(".flv")) {
      if (window.flvjs && window.flvjs.isSupported()) {
        const flvPlayer = window.flvjs.createPlayer({ type: "flv", url, isLive: true });
        flvPlayer.attachMediaElement(video);
        flvPlayer.load();
        players.set(video, { type: "flv", instance: flvPlayer });
      } else {
        showTip(tipEl, "当前浏览器不支持该格式，请检查播放器");
        return;
      }
    } else {
      video.src = url;
      video.load();
    }

    video.onerror = () => showTip(tipEl, "视频加载失败");
    video.play().catch(() => {});
  };

  const renderHome = async () => {
    const onlineEl = document.getElementById("home-online");
    const alertEl = document.getElementById("home-alerts");
    const keyEl = document.getElementById("home-key");
    if (!onlineEl && !alertEl && !keyEl) return;

    try {
      const [devices, events, recordings] = await Promise.all([
        apiFetch("/api/devices/"),
        apiFetch("/api/events/"),
        apiFetch("/api/recordings/"),
      ]);

      const deviceItems = devices.items || [];
      const eventItems = events.items || [];
      const recordingItems = recordings.items || [];

      const onlineCount = deviceItems.filter((item) => item.status === "online").length;
      const keyCount = recordingItems.filter((item) => item.is_key).length;

      if (onlineEl) onlineEl.textContent = String(onlineCount);
      if (alertEl) alertEl.textContent = String(eventItems.length);
      if (keyEl) keyEl.textContent = String(keyCount);
    } catch (error) {
      console.error(error);
      if (onlineEl) onlineEl.textContent = "--";
      if (alertEl) alertEl.textContent = "--";
      if (keyEl) keyEl.textContent = "--";
    }
  };

  const renderDashboard = async () => {
    const [devices, events, recordings, qualityRuntime, urgentEvents, majorEvents, minorEvents] =
      await Promise.all([
      apiFetch("/api/devices/"),
      apiFetch("/api/events/?page_size=500"),
      apiFetch("/api/recordings/"),
      apiFetch("/api/quality/runtime/?window=24h&limit=120&issue_only=1").catch(() => ({
        items: [],
        summary: { total: 0, quality_alert_total: 0, issues: {} },
      })),
      apiFetch("/api/events/?page_size=1&level=3").catch(() => ({ total: 0 })),
      apiFetch("/api/events/?page_size=1&level=2").catch(() => ({ total: 0 })),
      apiFetch("/api/events/?page_size=1&level=1").catch(() => ({ total: 0 })),
    ]);

    const deviceItems = devices.items || [];
    const eventItems = events.items || [];
    const recordingItems = recordings.items || [];

    const onlineCount = deviceItems.filter((item) => item.status === "online").length;
    const totalCount = deviceItems.length || 0;
    const onlineRate = totalCount ? Math.round((onlineCount / totalCount) * 100) : 0;

    const streamCount = deviceItems.filter((item) => item.stream_url).length;
    const keyCountRaw = Number(recordings.key_count);
    const keyCount = Number.isFinite(keyCountRaw)
      ? Math.max(0, Math.round(keyCountRaw))
      : recordingItems.filter((item) => item.is_key).length;
    const alertTotalRaw = Number(events.total);
    const alertTotal = Number.isFinite(alertTotalRaw)
      ? Math.max(0, Math.round(alertTotalRaw))
      : eventItems.length;

    const urgentCountRaw = Number(urgentEvents.total);
    const majorCountRaw = Number(majorEvents.total);
    const minorCountRaw = Number(minorEvents.total);
    const levelCount = { 1: 0, 2: 0, 3: 0 };
    levelCount[3] = Number.isFinite(urgentCountRaw)
      ? Math.max(0, Math.round(urgentCountRaw))
      : eventItems.filter((item) => Number(item.level) === 3).length;
    levelCount[2] = Number.isFinite(majorCountRaw)
      ? Math.max(0, Math.round(majorCountRaw))
      : eventItems.filter((item) => Number(item.level) === 2).length;
    levelCount[1] = Number.isFinite(minorCountRaw)
      ? Math.max(0, Math.round(minorCountRaw))
      : eventItems.filter((item) => Number(item.level) === 1).length;

    const onlineMetric = document.getElementById("metric-online");
    const onlineDesc = document.getElementById("metric-online-desc");
    const alertMetric = document.getElementById("metric-alerts");
    const alertDesc = document.getElementById("metric-alerts-desc");
    const streamMetric = document.getElementById("metric-streams");
    const clipMetric = document.getElementById("metric-clips");
    const qualityMetric = document.getElementById("metric-quality");
    const qualityDesc = document.getElementById("metric-quality-desc");

    if (onlineMetric) onlineMetric.textContent = `${onlineCount}/${totalCount}`;
    if (onlineDesc) onlineDesc.textContent = `在线率 ${onlineRate}%`;
    if (alertMetric) alertMetric.textContent = String(alertTotal);
    if (alertDesc) {
      alertDesc.textContent = `紧急 ${levelCount[3]} / 重要 ${levelCount[2]} / 一般 ${levelCount[1]}`;
    }
    if (streamMetric) streamMetric.textContent = String(streamCount);
    if (clipMetric) clipMetric.textContent = String(keyCount);

    const qualitySummary = qualityRuntime?.summary || {};
    const qualityAlertTotal = Number(qualitySummary.quality_alert_total || 0);
    const qualityIssuesMap = qualitySummary.issues || {};
    const qualityIssueLabels = {
      brightness_low: "画面过暗",
      brightness_high: "画面过亮",
      contrast_low: "对比度过低",
      blur: "画面模糊",
      noise_high: "噪声过高",
      color_cast: "偏色异常",
      frame_freeze: "画面冻结",
    };
    const issueEntries = Object.entries(qualityIssuesMap)
      .map(([key, value]) => ({ key: String(key), count: Number(value || 0) }))
      .filter((item) => item.key && item.count > 0)
      .sort((a, b) => b.count - a.count);
    const topIssue = issueEntries[0] || null;
    if (qualityMetric) qualityMetric.textContent = String(qualityAlertTotal);
    if (qualityDesc) {
      qualityDesc.textContent = topIssue
        ? `主要问题 ${qualityIssueLabels[topIssue.key] || topIssue.key}（${topIssue.count}）`
        : "主要问题 --";
    }

    const alertList = document.getElementById("dashboard-alerts");
    if (alertList) {
      alertList.innerHTML = "";
      if (!eventItems.length) {
        alertList.innerHTML = "<li>暂无数据</li>";
      } else {
        eventItems.slice(0, 5).forEach((item) => {
          const li = document.createElement("li");
          const typeLabel = typeLabels[item.event_type] || item.event_type;
          const levelLabel = levelLabels[item.level] || item.level;
          li.textContent = `${formatTime(item.occurred_at)} - ${typeLabel} - ${
            item.device__name || "--"
          } - ${levelLabel}`;
          alertList.appendChild(li);
        });
      }
    }

    const qualityList = document.getElementById("dashboard-quality-issues");
    if (qualityList) {
      qualityList.innerHTML = "";
      if (!issueEntries.length) {
        qualityList.innerHTML = "<li>暂无数据</li>";
      } else {
        issueEntries.slice(0, 6).forEach((row) => {
          const li = document.createElement("li");
          li.textContent = `${qualityIssueLabels[row.key] || row.key}：${row.count}`;
          qualityList.appendChild(li);
        });
      }
    }
    const qualityUpdated = document.getElementById("dashboard-quality-updated");
    if (qualityUpdated) {
      const updatedText = qualityRuntime?.updated_at ? formatTimeLocal(qualityRuntime.updated_at) : "--";
      qualityUpdated.textContent = `更新时间 ${updatedText}`;
    }
    const qualityTrendTargets = [
      document.getElementById("dashboard-quality-trend-chart"),
      document.getElementById("devices-quality-trend-chart"),
    ].filter(Boolean);
    if (qualityTrendTargets.length) {
      const points = Array.isArray(qualityRuntime?.trend_points)
        ? qualityRuntime.trend_points
            .map((item) => ({
              label: String(item?.label || ""),
              count: Number(item?.count || 0),
            }))
            .filter((item) => Number.isFinite(item.count) && item.count >= 0)
        : [];
      qualityTrendTargets.forEach((target) => renderMiniTrend(target, points));
    }

    const player = document.getElementById("dashboard-player");
    const mjpeg = document.getElementById("dashboard-mjpeg");
    const tip = document.getElementById("dashboard-player-tip");
    const title = document.getElementById("dashboard-player-title");
    const firstPlayable = deviceItems.find((item) => item.stream_url);
    if (title) {
      title.textContent = firstPlayable
        ? `设备：${firstPlayable.name || firstPlayable.device_id || "未命名"}`
        : "未选择视频源";
    }
    if (player) {
      loadStream(player, mjpeg, firstPlayable ? firstPlayable.stream_url : "", tip);
    }

    const trendTargets = [
      document.getElementById("dashboard-trend-chart"),
      document.getElementById("devices-trend-chart"),
    ].filter(Boolean);
    if (trendTargets.length) {
      const now = new Date();
      now.setMinutes(0, 0, 0);
      const points = [];
      for (let i = 11; i >= 0; i -= 1) {
        const bucketStart = new Date(now.getTime() - i * 3600 * 1000);
        const bucketEnd = new Date(bucketStart.getTime() + 3600 * 1000);
        const count = eventItems.reduce((total, item) => {
          const date = new Date(item.occurred_at);
          if (Number.isNaN(date.getTime())) return total;
          if (date >= bucketStart && date < bucketEnd) return total + 1;
          return total;
        }, 0);
        points.push({
          label: `${pad(bucketStart.getHours())}:00-${pad(bucketEnd.getHours())}:00`,
          count,
        });
      }
      trendTargets.forEach((target) => renderMiniTrend(target, points));
    }
  };

  const initTrafficStream = () => {
    const holder = document.getElementById("traffic-stream-meta");
    if (!holder) return;
    const directVideoUrl = sanitizeStreamUrl(holder.dataset.video || "");
    const primaryUrl = sanitizeStreamUrl(holder.dataset.primary || "");
    const fallbackUrl = sanitizeStreamUrl(holder.dataset.fallback || "");
    const captureUrl = sanitizeStreamUrl(holder.dataset.capture || "");
    const liveApi = holder.dataset.liveApi || "/api/traffic/live/";
    const url = primaryUrl || fallbackUrl || directVideoUrl;
    const player = document.getElementById("traffic-player");
    const mjpeg = document.getElementById("traffic-mjpeg");
    const tip = document.getElementById("traffic-player-tip");
    const liveCountEl = document.getElementById("traffic-live-vehicle-count");
    const liveSubEl = document.getElementById("traffic-live-vehicle-sub");
    const liveSyncEl = document.getElementById("traffic-live-vehicle-sync");
    localStorage.removeItem("streamCooldownUntil");
    if (!player) return;
    const loadFallback = () => {
      if (fallbackUrl && fallbackUrl !== primaryUrl) {
        loadStream(player, mjpeg, fallbackUrl, tip);
        return;
      }
      if (directVideoUrl) {
        loadStream(player, mjpeg, directVideoUrl, tip);
        return;
      }
      if (captureUrl && captureUrl !== primaryUrl && captureUrl !== fallbackUrl) {
        loadStream(player, mjpeg, captureUrl, tip);
        return;
      }
      loadStream(player, mjpeg, "", tip);
    };

    if (primaryUrl) {
      loadStream(player, mjpeg, primaryUrl, tip);
      const fallbackTimer = setTimeout(() => {
        const mjpegVisible = !!mjpeg && mjpeg.style.display !== "none";
        const videoVisible = player.style.display !== "none";
        const mjpegReady = mjpegVisible && (mjpeg.naturalWidth || 0) > 0;
        const videoReady = videoVisible && player.readyState >= 2;
        if (!mjpegReady && !videoReady) {
          loadFallback();
        }
      }, 4000);
      if (mjpeg) {
        mjpeg.addEventListener("load", () => clearTimeout(fallbackTimer), { once: true });
      }
      player.addEventListener("loadeddata", () => clearTimeout(fallbackTimer), { once: true });
    } else if (url) {
      loadStream(player, mjpeg, url, tip);
    } else {
      loadStream(player, mjpeg, "", tip);
    }

    if (!liveCountEl && !liveSubEl && !liveSyncEl) return;
    if (trafficLiveTimer) {
      clearInterval(trafficLiveTimer);
      trafficLiveTimer = null;
    }

    const applyLive = (payload, isFallback = false) => {
      const countRaw = Number(payload?.current_count);
      const count = Number.isFinite(countRaw) ? Math.max(0, Math.round(countRaw)) : 0;
      if (liveCountEl) liveCountEl.textContent = String(count);
      if (liveSubEl) liveSubEl.textContent = `当前画面车辆总数 ${count}`;
      if (liveSyncEl) {
        liveSyncEl.classList.remove("up", "down");
        if (isFallback) {
          liveSyncEl.textContent = "回退估算";
          liveSyncEl.classList.add("down");
        } else {
          liveSyncEl.textContent = "已同步";
          liveSyncEl.classList.add("up");
        }
      }
    };

    const markLiveError = () => {
      if (!liveSyncEl) return;
      liveSyncEl.classList.remove("up");
      liveSyncEl.classList.add("down");
      liveSyncEl.textContent = "同步失败";
    };

    const pullLive = async () => {
      try {
        const data = await apiFetch(liveApi);
        applyLive(data, data?.ok === false);
      } catch (error) {
        console.error(error);
        markLiveError();
      }
    };

    pullLive();
    trafficLiveTimer = setInterval(pullLive, 1500);
  };

  const initPersonnelStream = () => {
    const holder = document.getElementById("personnel-stream-meta");
    if (!holder) return;
    const liveApi = holder.dataset.liveApi || "/api/personnel/live/";
    let liveQuery = "";
    try {
      liveQuery = new URL(liveApi, window.location.origin).search || "";
    } catch (_err) {
      liveQuery = "";
    }
    const withLiveQuery = (basePath) => {
      if (!liveQuery) return basePath;
      return `${basePath}${liveQuery}`;
    };
    const legacyUrl = sanitizeStreamUrl(holder.dataset.url || "");
    const defaultPrimaryUrl = sanitizeStreamUrl(withLiveQuery("/api/personnel/overlay/stream/"));
    const defaultCaptureUrl = sanitizeStreamUrl(withLiveQuery("/api/personnel/overlay/capture/"));
    const primaryUrl = sanitizeStreamUrl(holder.dataset.primary || "") || defaultPrimaryUrl;
    const fallbackUrl = sanitizeStreamUrl(holder.dataset.fallback || "") || legacyUrl;
    const captureUrl = sanitizeStreamUrl(holder.dataset.capture || "") || defaultCaptureUrl;
    const url = primaryUrl || fallbackUrl || captureUrl;
    const player = document.getElementById("personnel-player");
    const mjpeg = document.getElementById("personnel-mjpeg");
    const tip = document.getElementById("personnel-player-tip");
    const liveCountEl = document.getElementById("personnel-live-count");
    const recognizedTodayEl = document.getElementById("personnel-recognized-today");
    const recognizedHourEl = document.getElementById("personnel-recognized-hour");
    const liveSyncEl = document.getElementById("personnel-live-sync");
    // Clear any stale cooldown that can block /capture reconnects.
    localStorage.removeItem("streamCooldownUntil");
    if (player && (primaryUrl || fallbackUrl || captureUrl)) {
      const loadFallback = () => {
        if (fallbackUrl && fallbackUrl !== primaryUrl) {
          loadStream(player, mjpeg, fallbackUrl, tip);
          return;
        }
        if (captureUrl && captureUrl !== primaryUrl && captureUrl !== fallbackUrl) {
          loadStream(player, mjpeg, captureUrl, tip);
          return;
        }
        loadStream(player, mjpeg, "", tip);
      };
      if (primaryUrl) {
        loadStream(player, mjpeg, primaryUrl, tip);
        const fallbackTimer = setTimeout(() => {
          const mjpegVisible = !!mjpeg && mjpeg.style.display !== "none";
          const videoVisible = player.style.display !== "none";
          const mjpegReady = mjpegVisible && (mjpeg.naturalWidth || 0) > 0;
          const videoReady = videoVisible && player.readyState >= 2;
          if (!mjpegReady && !videoReady) {
            loadFallback();
          }
        }, 4000);
        if (mjpeg) {
          mjpeg.addEventListener("load", () => clearTimeout(fallbackTimer), { once: true });
        }
        player.addEventListener("loadeddata", () => clearTimeout(fallbackTimer), { once: true });
      } else {
        loadStream(player, mjpeg, url, tip);
      }
    } else if (player) {
      loadStream(player, mjpeg, "", tip);
    }
    if (!liveCountEl && !recognizedTodayEl && !recognizedHourEl && !liveSyncEl) return;

    if (personnelLiveTimer) {
      clearInterval(personnelLiveTimer);
      personnelLiveTimer = null;
    }

    const applyLive = (payload, isFallback = false) => {
      const countRaw = Number(
        payload?.current_count ?? payload?.person_count ?? payload?.total_count ?? payload?.count
      );
      const count = Number.isFinite(countRaw) ? Math.max(0, Math.round(countRaw)) : 0;
      if (liveCountEl) liveCountEl.textContent = String(count);
      const recognizedTodayRaw = Number(
        payload?.recognized_today_count ?? payload?.face_today_count ?? payload?.entry_today_count
      );
      const recognizedToday = Number.isFinite(recognizedTodayRaw)
        ? Math.max(0, Math.round(recognizedTodayRaw))
        : count;
      if (recognizedTodayEl) recognizedTodayEl.textContent = String(recognizedToday);

      const recognizedHourRaw = Number(
        payload?.recognized_last_hour_count ??
          payload?.face_last_hour_count ??
          payload?.entry_last_hour_count
      );
      const recognizedHour = Number.isFinite(recognizedHourRaw)
        ? Math.max(0, Math.round(recognizedHourRaw))
        : count;
      if (recognizedHourEl) recognizedHourEl.textContent = String(recognizedHour);
      if (liveSyncEl) {
        liveSyncEl.classList.remove("up", "down");
        if (isFallback) {
          liveSyncEl.textContent = "回退估算";
          liveSyncEl.classList.add("down");
        } else {
          liveSyncEl.textContent = "已同步";
          liveSyncEl.classList.add("up");
        }
      }
    };

    const markLiveError = () => {
      if (!liveSyncEl) return;
      liveSyncEl.classList.remove("up");
      liveSyncEl.classList.add("down");
      liveSyncEl.textContent = "同步失败";
    };

    const pullLive = async () => {
      try {
        const data = await apiFetch(liveApi);
        applyLive(data, data?.ok === false);
      } catch (error) {
        console.error(error);
        markLiveError();
      }
    };

    pullLive();
    personnelLiveTimer = setInterval(pullLive, 1000);
  };

  const syncHeroHeights = () => {
    const heroes = document.querySelectorAll(".traffic-hero");
    if (!heroes.length) return;
    const isMobile = window.matchMedia("(max-width: 1100px)").matches;
    heroes.forEach((hero) => {
      const left = hero.querySelector(".traffic-hero-left");
      const right = hero.querySelector(".traffic-hero-right");
      if (!left || !right) return;
      const streamPanels = Array.from(
        left.querySelectorAll(".stream-panel, .personnel-stream-panel")
      );
      const resizablePanels = streamPanels.filter(
        (panel) => !panel.classList.contains("traffic-recognition-panel")
      );
      if (isMobile) {
        left.style.height = "";
        left.style.maxHeight = "";
        left.style.minHeight = "";
        streamPanels.forEach((panel) => {
          panel.style.height = "";
          panel.style.maxHeight = "";
          panel.style.minHeight = "";
        });
        return;
      }
      left.style.height = "";
      left.style.maxHeight = "";
      left.style.minHeight = "";
      streamPanels.forEach((panel) => {
        panel.style.height = "";
        panel.style.maxHeight = "";
        panel.style.minHeight = "";
      });
      if (!resizablePanels.length) {
        return;
      }
      const target = right.querySelector(".traffic-panel:last-child");
      if (!target) return;
      const panel = resizablePanels[resizablePanels.length - 1];
      const rightHeight = Math.ceil(
        target.getBoundingClientRect().bottom - right.getBoundingClientRect().top
      );
      if (!Number.isFinite(rightHeight) || rightHeight <= 0) return;
      left.style.height = `${rightHeight}px`;
      left.style.maxHeight = `${rightHeight}px`;
      left.style.minHeight = `${rightHeight}px`;
      const leftRect = left.getBoundingClientRect();
      const panelRect = panel.getBoundingClientRect();
      const panelTop = panelRect.top - leftRect.top;
      const nextHeight = Math.max(0, rightHeight - panelTop);
      panel.style.height = `${nextHeight}px`;
      panel.style.maxHeight = `${nextHeight}px`;
      panel.style.minHeight = `${nextHeight}px`;
    });
  };

  const initTrafficStats = () => {
    const plateTodayEl = document.querySelector('[data-traffic-value="plate-today"]');
    const plateHourEl = document.querySelector('[data-traffic-value="plate-hour"]');
    const speedAvgEl = document.querySelector('[data-traffic-value="speed-avg"]');
    const speedDeltaEl = document.querySelector('[data-traffic-value="speed-delta"]');
    const speedTrendEl = document.querySelector('[data-traffic-value="speed-trend"]');
    const flowTodayEl = document.querySelector('[data-traffic-value="flow-today"]');
    const flowSubEl = document.querySelector('[data-traffic-value="flow-sub"]');
    const parkingTodayEl = document.querySelector('[data-traffic-value="parking-today"]');
    const parkingSubEl = document.querySelector('[data-traffic-value="parking-sub"]');
    const donutEl = document.querySelector("[data-traffic-donut]");
    const parkingPctEl = document.querySelector('[data-traffic-value="traffic-parking-pct"]');
    const parkingPctTextEl = document.querySelector('[data-traffic-value="traffic-parking-pct-text"]');
    const normalPctEl = document.querySelector('[data-traffic-value="traffic-normal-pct"]');
    const overPctEl = document.querySelector('[data-traffic-value="traffic-over-pct"]');
    const levelUrgentEl = document.querySelector('[data-traffic-value="traffic-level-urgent"]');
    const levelMajorEl = document.querySelector('[data-traffic-value="traffic-level-major"]');
    const levelMinorEl = document.querySelector('[data-traffic-value="traffic-level-minor"]');
    const trackerStatusEl = document.querySelector('[data-traffic-runtime="tracker-status"]');
    const trackerSubEl = document.querySelector('[data-traffic-runtime="tracker-sub"]');
    const modelProfileEl = document.querySelector('[data-traffic-runtime="model-profile"]');
    const modelSubEl = document.querySelector('[data-traffic-runtime="model-sub"]');
    const sahiStatusEl = document.querySelector('[data-traffic-runtime="sahi-status"]');
    const sahiSubEl = document.querySelector('[data-traffic-runtime="sahi-sub"]');
    const ocrStatusEl = document.querySelector('[data-traffic-runtime="ocr-status"]');
    const ocrSubEl = document.querySelector('[data-traffic-runtime="ocr-sub"]');
    const freshStatusEl = document.querySelector('[data-traffic-runtime="fresh-status"]');
    const freshnessEl = document.querySelector('[data-traffic-runtime="freshness"]');

    const alertsRuntimeTrackerEl = document.getElementById("alerts-runtime-tracker");
    const alertsRuntimeTrackerSubEl = document.getElementById("alerts-runtime-tracker-sub");
    const alertsRuntimeModelEl = document.getElementById("alerts-runtime-model");
    const alertsRuntimeModelSubEl = document.getElementById("alerts-runtime-model-sub");
    const alertsRuntimeSahiEl = document.getElementById("alerts-runtime-sahi");
    const alertsRuntimeSahiSubEl = document.getElementById("alerts-runtime-sahi-sub");
    const alertsRuntimeOcrEl = document.getElementById("alerts-runtime-ocr");
    const alertsRuntimeOcrSubEl = document.getElementById("alerts-runtime-ocr-sub");
    const alertsRuntimeStatusEl = document.getElementById("alerts-runtime-status");
    const alertsRuntimeHeartbeatEl = document.getElementById("alerts-runtime-heartbeat");

    const hasKpiTargets = !!(plateTodayEl || flowTodayEl || donutEl);
    const hasRuntimeTargets = !!(
      trackerStatusEl ||
      trackerSubEl ||
      modelProfileEl ||
      modelSubEl ||
      sahiStatusEl ||
      sahiSubEl ||
      ocrStatusEl ||
      ocrSubEl ||
      freshStatusEl ||
      freshnessEl ||
      alertsRuntimeTrackerEl ||
      alertsRuntimeSahiEl ||
      alertsRuntimeOcrEl ||
      alertsRuntimeStatusEl
    );

    if (!hasKpiTargets && !hasRuntimeTargets) return;

    const statusMeta = {
      online: { label: "在线", badge: "success", textClass: "status-online" },
      stale: { label: "延迟", badge: "warning", textClass: "status-stale" },
      offline: { label: "离线", badge: "danger", textClass: "status-offline" },
      unknown: { label: "未知", badge: "info", textClass: "status-unknown" },
    };

    const applyBadgeClass = (el, key) => {
      if (!el) return;
      el.classList.remove("warning", "danger", "info");
      if (key === "stale") el.classList.add("warning");
      if (key === "offline") el.classList.add("danger");
      if (key === "unknown") el.classList.add("info");
    };
    const boolLabel = (value) => (value ? "ON" : "OFF");
    const toFixedOrDash = (value, digits = 1) => {
      const num = Number(value);
      return Number.isFinite(num) ? num.toFixed(digits) : "--";
    };
    const intOrDash = (value) => {
      const num = Number(value);
      return Number.isFinite(num) ? String(Math.max(0, Math.round(num))) : "--";
    };
    const setToggleBadge = (el, enabled, onLabel, offLabel, warnWhenOff = false) => {
      if (!el) return;
      el.textContent = enabled ? onLabel : offLabel;
      el.classList.remove("warning", "danger", "info");
      if (!enabled && warnWhenOff) el.classList.add("warning");
    };
    const setRuntimeValueClass = (el, key) => {
      if (!el) return;
      el.classList.remove("status-online", "status-stale", "status-offline", "status-unknown");
      if (key) el.classList.add(`status-${key}`);
    };

    const update = (data) => {
      if (hasKpiTargets) {
        const plateToday = data?.plate_today_count ?? 0;
        const plateHour = data?.plate_last_hour_count ?? 0;
        if (plateTodayEl) plateTodayEl.textContent = String(plateToday);
        if (plateHourEl) plateHourEl.textContent = `最近 1 小时 +${plateHour}`;

        const speedAvg = data?.speed_today_avg ?? 0;
        const speedDelta = data?.speed_delta ?? 0;
        const speedTrend = data?.speed_trend ?? 0;
        if (speedAvgEl) speedAvgEl.textContent = `${speedAvg} km/h`;
        if (speedDeltaEl) {
          const sign = speedDelta > 0 ? "+" : "";
          speedDeltaEl.textContent = `较昨日 ${sign}${speedDelta} km/h`;
        }
        if (speedTrendEl) {
          const sign = speedTrend > 0 ? "+" : "";
          speedTrendEl.textContent = `${sign}${speedTrend}%`;
          speedTrendEl.classList.remove("up", "down");
          if (speedTrend > 0) speedTrendEl.classList.add("up");
          else if (speedTrend < 0) speedTrendEl.classList.add("down");
        }

        const flowToday = data?.flow_today_count ?? 0;
        const flowHour = data?.flow_last_hour_count ?? 0;
        const flowPeak = data?.flow_peak_window || "--";
        if (flowTodayEl) flowTodayEl.textContent = `${flowToday} 辆`;
        if (flowSubEl) flowSubEl.textContent = `近 1 小时 ${flowHour} · 高峰 ${flowPeak}`;

        const parkingToday = data?.parking_today_count ?? 0;
        const parkingHour = data?.parking_last_hour_count ?? 0;
        const parkingThreshold = data?.parking_threshold_seconds ?? 180;
        if (parkingTodayEl) parkingTodayEl.textContent = `${parkingToday} 起`;
        if (parkingSubEl) {
          parkingSubEl.textContent = `近 1 小时 ${parkingHour} · 阈值 ${parkingThreshold} 秒`;
        }

        const normalPct = data?.traffic_normal_pct ?? 0;
        const parkingPct = data?.traffic_parking_pct ?? 0;
        const overPct = data?.traffic_over_pct ?? 0;
        if (parkingPctEl) parkingPctEl.textContent = `${parkingPct}%`;
        if (parkingPctTextEl) parkingPctTextEl.textContent = String(parkingPct);
        if (normalPctEl) normalPctEl.textContent = String(normalPct);
        if (overPctEl) overPctEl.textContent = String(overPct);
        if (donutEl && data?.traffic_donut_background) {
          donutEl.style.background = data.traffic_donut_background;
        }

        if (levelUrgentEl) levelUrgentEl.textContent = String(data?.traffic_level_urgent ?? 0);
        if (levelMajorEl) levelMajorEl.textContent = String(data?.traffic_level_major ?? 0);
        if (levelMinorEl) levelMinorEl.textContent = String(data?.traffic_level_minor ?? 0);
      }

      if (hasRuntimeTargets) {
        const runtime = data?.runtime || {};
        const configuredTracker = runtime.tracker_backend_configured || "--";
        const runtimeTracker = runtime.tracker_backend_runtime || configuredTracker;
        const trackerSource = runtime.tracker_backend_source === "event" ? "运行" : "配置";

        const persistRuntimeNum = Number(runtime.track_persist_seconds_runtime);
        const persistConfiguredNum = Number(runtime.track_persist_seconds_configured);
        const persistRuntime = Number.isFinite(persistRuntimeNum)
          ? persistRuntimeNum.toFixed(1)
          : "--";
        const persistConfigured = Number.isFinite(persistConfiguredNum)
          ? persistConfiguredNum.toFixed(1)
          : "--";

        const trafficModel = runtime.traffic_model_runtime || "--";
        const plateModel = runtime.plate_model_runtime || "--";
        const trafficProfile = runtime.traffic_profile_runtime || "--";
        const plateProfile = runtime.plate_profile_runtime || "--";
        const sahiConfigured = Boolean(runtime.sahi_enabled_configured);
        const sahiRuntime = Boolean(runtime.sahi_enabled_runtime);
        const sahiSource = runtime.sahi_source === "event" ? "运行" : "配置";
        const sahiH = intOrDash(runtime.sahi_slice_height_runtime);
        const sahiW = intOrDash(runtime.sahi_slice_width_runtime);
        const sahiOvH = toFixedOrDash(runtime.sahi_overlap_height_ratio_runtime, 2);
        const sahiOvW = toFixedOrDash(runtime.sahi_overlap_width_ratio_runtime, 2);
        const sahiReason = String(runtime.sahi_disabled_reason || "").trim();

        const ocrGateRuntime = toFixedOrDash(runtime.ocr_conf_gate_runtime, 2);
        const ocrGateConfigured = toFixedOrDash(runtime.ocr_conf_gate_configured, 2);
        const ocrRecalRuntime = Boolean(runtime.ocr_recalibrate_enabled_runtime);
        const ocrRecalSource = runtime.ocr_recalibrate_source === "event" ? "运行" : "配置";
        const ocrRaw = toFixedOrDash(runtime.ocr_conf_raw_last, 2);
        const ocrCal = toFixedOrDash(runtime.ocr_conf_calibrated_last, 2);
        const ocrFinal = toFixedOrDash(runtime.ocr_conf_final_last, 2);
        const ocrQuality = toFixedOrDash(runtime.ocr_recalibration_quality_last, 2);
        const ocrMinQuality = toFixedOrDash(runtime.ocr_recalibration_min_quality_runtime, 2);

        const statusKey = runtime.runtime_status || "unknown";
        const status = statusMeta[statusKey] || statusMeta.unknown;
        const ageRaw = runtime.last_event_age_seconds;
        const age = Number(ageRaw);
        const ageText = Number.isFinite(age) ? `${Math.max(0, Math.round(age))}s 前` : "暂无事件";
        const lastAt = runtime.last_event_at ? formatTime(runtime.last_event_at) : "--";

        if (trackerSubEl) {
          trackerSubEl.textContent = `配置 ${configuredTracker} · 运行 ${runtimeTracker}（${trackerSource}）· persist ${persistRuntime}s`;
        }
        if (trackerStatusEl) {
          trackerStatusEl.textContent = status.label;
          applyBadgeClass(trackerStatusEl, statusKey);
        }
        if (modelSubEl) {
          modelSubEl.textContent = `traffic ${trafficModel} · plate ${plateModel}`;
        }
        if (modelProfileEl) {
          modelProfileEl.textContent = `${trafficProfile}/${plateProfile}`;
        }
        if (sahiSubEl) {
          const reasonTail = !sahiRuntime && sahiReason ? ` · ${sahiReason}` : "";
          sahiSubEl.textContent =
            `配置 ${boolLabel(sahiConfigured)} · 运行 ${boolLabel(sahiRuntime)}（${sahiSource}）` +
            ` · slice ${sahiH}x${sahiW} · ov ${sahiOvH}/${sahiOvW}${reasonTail}`;
        }
        if (sahiStatusEl) {
          setToggleBadge(sahiStatusEl, sahiRuntime, "SAHI ON", "SAHI OFF", true);
        }
        if (ocrSubEl) {
          ocrSubEl.textContent =
            `阈值 ${ocrGateRuntime}（配 ${ocrGateConfigured}） · 重标定 ${boolLabel(ocrRecalRuntime)}（${ocrRecalSource}）` +
            ` · raw/cal/final ${ocrRaw}/${ocrCal}/${ocrFinal} · 质量 ${ocrQuality}/${ocrMinQuality}`;
        }
        if (ocrStatusEl) {
          setToggleBadge(ocrStatusEl, ocrRecalRuntime, "RECAL ON", "RECAL OFF");
        }
        if (freshnessEl) {
          freshnessEl.textContent = `最近事件 ${ageText} · ${lastAt}`;
        }
        if (freshStatusEl) {
          freshStatusEl.textContent = status.label;
          applyBadgeClass(freshStatusEl, statusKey);
        }

        if (alertsRuntimeTrackerEl) alertsRuntimeTrackerEl.textContent = runtimeTracker;
        if (alertsRuntimeTrackerSubEl) {
          alertsRuntimeTrackerSubEl.textContent = `配置 ${configuredTracker} · persist ${persistConfigured}s`;
        }
        if (alertsRuntimeModelEl) alertsRuntimeModelEl.textContent = trafficModel;
        if (alertsRuntimeModelSubEl) {
          alertsRuntimeModelSubEl.textContent = `plate ${plateModel} · profile ${trafficProfile}/${plateProfile}`;
        }
        if (alertsRuntimeSahiEl) {
          alertsRuntimeSahiEl.textContent = sahiRuntime ? "ON" : "OFF";
          setRuntimeValueClass(alertsRuntimeSahiEl, sahiRuntime ? "online" : "stale");
        }
        if (alertsRuntimeSahiSubEl) {
          const reasonTail = !sahiRuntime && sahiReason ? ` · ${sahiReason}` : "";
          alertsRuntimeSahiSubEl.textContent =
            `配置 ${boolLabel(sahiConfigured)} · 运行 ${boolLabel(sahiRuntime)}（${sahiSource}）` +
            ` · slice ${sahiH}x${sahiW} · ov ${sahiOvH}/${sahiOvW}${reasonTail}`;
        }
        if (alertsRuntimeOcrEl) {
          alertsRuntimeOcrEl.textContent = ocrRecalRuntime ? "ON" : "OFF";
          setRuntimeValueClass(alertsRuntimeOcrEl, ocrRecalRuntime ? "online" : "stale");
        }
        if (alertsRuntimeOcrSubEl) {
          alertsRuntimeOcrSubEl.textContent =
            `阈值 ${ocrGateRuntime}（配 ${ocrGateConfigured}） · 重标定 ${boolLabel(ocrRecalRuntime)}（${ocrRecalSource}）` +
            ` · raw/cal/final ${ocrRaw}/${ocrCal}/${ocrFinal} · 质量 ${ocrQuality}/${ocrMinQuality}`;
        }
        if (alertsRuntimeStatusEl) {
          alertsRuntimeStatusEl.textContent = status.label;
          setRuntimeValueClass(alertsRuntimeStatusEl, statusKey);
        }
        if (alertsRuntimeHeartbeatEl) {
          alertsRuntimeHeartbeatEl.textContent = `最近事件 ${ageText} · ${lastAt}`;
        }
      }
    };

    let timer = null;
    const fetchStats = async () => {
      try {
        const data = await apiFetch("/api/traffic/stats/");
        update(data);
      } catch (error) {
        console.error(error);
      }
    };
    fetchStats();
    timer = setInterval(fetchStats, 10000);
    window.addEventListener("pagehide", () => {
      if (timer) clearInterval(timer);
    });
  };

  const initModuleRuntime = () => {
    const envStatusEl = document.getElementById("env-runtime-status");
    const envFreshnessEl = document.getElementById("env-runtime-freshness");
    const envModelSubEl = document.getElementById("env-runtime-model-sub");
    const envProfileEl = document.getElementById("env-runtime-profile");
    const envSahiSubEl = document.getElementById("env-runtime-sahi-sub");
    const envSahiStatusEl = document.getElementById("env-runtime-sahi-status");
    const envFeatureSubEl = document.getElementById("env-runtime-feature-sub");
    const envEnhanceEl = document.getElementById("env-runtime-enhance");

    const personnelStatusEl = document.getElementById("personnel-runtime-status");
    const personnelFreshnessEl = document.getElementById("personnel-runtime-freshness");
    const personnelModelSubEl = document.getElementById("personnel-runtime-model-sub");
    const personnelProfileEl = document.getElementById("personnel-runtime-profile");
    const personnelFusionSubEl = document.getElementById("personnel-runtime-fusion-sub");
    const personnelFusionEl = document.getElementById("personnel-runtime-fusion");

    const hasEnvironmentTargets = !!(
      envStatusEl ||
      envFreshnessEl ||
      envModelSubEl ||
      envProfileEl ||
      envSahiSubEl ||
      envSahiStatusEl ||
      envFeatureSubEl ||
      envEnhanceEl
    );
    const hasPersonnelTargets = !!(
      personnelStatusEl ||
      personnelFreshnessEl ||
      personnelModelSubEl ||
      personnelProfileEl ||
      personnelFusionSubEl ||
      personnelFusionEl
    );
    if (!hasEnvironmentTargets && !hasPersonnelTargets) return;

    const statusMeta = {
      online: { label: "在线", badge: "success" },
      stale: { label: "延迟", badge: "warning" },
      offline: { label: "离线", badge: "danger" },
      unknown: { label: "未知", badge: "info" },
    };

    const applyBadgeClass = (el, key) => {
      if (!el) return;
      el.classList.remove("warning", "danger", "info");
      if (key === "stale") el.classList.add("warning");
      if (key === "offline") el.classList.add("danger");
      if (key === "unknown") el.classList.add("info");
    };

    const boolLabel = (value) => (value ? "ON" : "OFF");
    const toFixedOrDash = (value, digits = 2) => {
      const num = Number(value);
      return Number.isFinite(num) ? num.toFixed(digits) : "--";
    };
    const intOrDash = (value) => {
      const num = Number(value);
      return Number.isFinite(num) ? String(Math.max(0, Math.round(num))) : "--";
    };
    const setToggleBadge = (el, enabled, onLabel, offLabel, warnWhenOff = false) => {
      if (!el) return;
      el.textContent = enabled ? onLabel : offLabel;
      el.classList.remove("warning", "danger", "info");
      if (!enabled && warnWhenOff) el.classList.add("warning");
    };

    const ageText = (ageSeconds, lastAt) => {
      const age = Number(ageSeconds);
      const ago = Number.isFinite(age) ? `${Math.max(0, Math.round(age))}s 前` : "暂无事件";
      const timeText = lastAt ? formatTime(lastAt) : "--";
      return `最近事件 ${ago} · ${timeText}`;
    };

    const updateEnvironment = (runtime) => {
      if (!runtime || !hasEnvironmentTargets) return;
      const statusKey = runtime.runtime_status || "unknown";
      const status = statusMeta[statusKey] || statusMeta.unknown;
      const model = runtime.cnn_model_runtime || "--";
      const profile = runtime.cnn_profile_runtime || "--";
      const qualityRaw = runtime.vision_quality_last;
      const quality = Number.isFinite(Number(qualityRaw)) ? Number(qualityRaw).toFixed(1) : "--";
      const enhance = Boolean(runtime.image_enhance_runtime);
      const sahiConfigured = Boolean(runtime.sahi_enabled_configured);
      const sahiRuntime = Boolean(runtime.sahi_enabled_runtime);
      const sahiSource = runtime.sahi_source === "event" ? "运行" : "配置";
      const sahiH = intOrDash(runtime.sahi_slice_height_runtime);
      const sahiW = intOrDash(runtime.sahi_slice_width_runtime);
      const sahiOvH = toFixedOrDash(runtime.sahi_overlap_height_ratio_runtime, 2);
      const sahiOvW = toFixedOrDash(runtime.sahi_overlap_width_ratio_runtime, 2);
      const sahiReason = String(runtime.sahi_disabled_reason || "").trim();

      if (envStatusEl) {
        envStatusEl.textContent = status.label;
        applyBadgeClass(envStatusEl, statusKey);
      }
      if (envFreshnessEl) {
        envFreshnessEl.textContent = ageText(runtime.last_event_age_seconds, runtime.last_event_at);
      }
      if (envModelSubEl) {
        envModelSubEl.textContent = `${model} · profile ${profile}`;
      }
      if (envProfileEl) {
        envProfileEl.textContent = profile;
      }
      if (envSahiSubEl) {
        const reasonTail = !sahiRuntime && sahiReason ? ` · ${sahiReason}` : "";
        envSahiSubEl.textContent =
          `配置 ${boolLabel(sahiConfigured)} · 运行 ${boolLabel(sahiRuntime)}（${sahiSource}）` +
          ` · slice ${sahiH}x${sahiW} · ov ${sahiOvH}/${sahiOvW}${reasonTail}`;
      }
      if (envSahiStatusEl) {
        setToggleBadge(envSahiStatusEl, sahiRuntime, "SAHI ON", "SAHI OFF", true);
      }
      if (envFeatureSubEl) {
        envFeatureSubEl.textContent = `图像增强 ${boolLabel(enhance)} · 质量 ${quality}`;
      }
      if (envEnhanceEl) {
        envEnhanceEl.textContent = enhance ? "增强ON" : "增强OFF";
        envEnhanceEl.classList.remove("warning");
        if (!enhance) envEnhanceEl.classList.add("warning");
      }
    };

    const updatePersonnel = (runtime) => {
      if (!runtime || !hasPersonnelTargets) return;
      const statusKey = runtime.runtime_status || "unknown";
      const status = statusMeta[statusKey] || statusMeta.unknown;
      const model = runtime.cnn_model_runtime || "--";
      const poseModel = runtime.pose_model_runtime || "--";
      const profile = runtime.cnn_profile_runtime || "--";
      const reid = Boolean(runtime.reid_enabled_runtime);
      const gait = Boolean(runtime.gait_enabled_runtime);
      const thresholdNum = Number(runtime.fusion_threshold_configured);
      const threshold = Number.isFinite(thresholdNum) ? thresholdNum.toFixed(2) : "--";

      if (personnelStatusEl) {
        personnelStatusEl.textContent = status.label;
        applyBadgeClass(personnelStatusEl, statusKey);
      }
      if (personnelFreshnessEl) {
        personnelFreshnessEl.textContent = ageText(runtime.last_event_age_seconds, runtime.last_event_at);
      }
      if (personnelModelSubEl) {
        personnelModelSubEl.textContent = `${model} · pose ${poseModel}`;
      }
      if (personnelProfileEl) {
        personnelProfileEl.textContent = profile;
      }
      if (personnelFusionSubEl) {
        personnelFusionSubEl.textContent = `ReID ${boolLabel(reid)} · Gait ${boolLabel(gait)} · 阈值 ${threshold}`;
      }
      if (personnelFusionEl) {
        personnelFusionEl.classList.remove("warning");
        if (!reid && !gait) {
          personnelFusionEl.textContent = "融合OFF";
          personnelFusionEl.classList.add("warning");
        } else {
          personnelFusionEl.textContent = "融合ON";
        }
      }
    };

    let timer = null;
    const fetchRuntime = async () => {
      try {
        const data = await apiFetch("/api/module-runtime/");
        const items = data?.items || {};
        updateEnvironment(items.environment || {});
        updatePersonnel(items.personnel || {});
      } catch (error) {
        console.error(error);
      }
    };

    fetchRuntime();
    timer = setInterval(fetchRuntime, 10000);
    window.addEventListener("pagehide", () => {
      if (timer) clearInterval(timer);
    });
  };

  const initEventExports = () => {
    const buttons = document.querySelectorAll(".js-export-events");
    if (!buttons.length) return;
    buttons.forEach((btn) => {
      if (btn.dataset.bound) return;
      btn.dataset.bound = "1";
      btn.addEventListener("click", () => {
        const scope = (btn.dataset.scope || "").trim().toLowerCase();
        const query = new URLSearchParams(window.location.search);
        const exportParams = new URLSearchParams();
        const directKeys = [
          "device_id",
          "event_type",
          "level",
          "start",
          "end",
          "has_snapshot",
          "person_keyword",
          "identity_keyword",
          "min_fused_score",
          "has_fusion",
          "runtime_alert_only",
          "runtime_sahi_degraded",
          "runtime_ocr_low_quality",
          "keyword",
          "sort_by",
          "sort_order",
        ];
        directKeys.forEach((key) => {
          const value = (query.get(key) || "").trim();
          if (!value) return;
          if (key === "event_type" && value === "all") return;
          exportParams.set(key, value);
        });
        if (!exportParams.get("keyword")) {
          const keyword =
            (query.get("keyword") || "").trim() ||
            (query.get("plate_keyword") || "").trim() ||
            (query.get("person_keyword") || "").trim();
          if (keyword) exportParams.set("keyword", keyword);
        }
        if (scope) exportParams.set("scope", scope);
        const exportRange = (query.get("export_range") || "").trim().toLowerCase();
        if (page === "alerts" && exportRange === "page" && Array.isArray(pageState.alertCurrentIds)) {
          const ids = pageState.alertCurrentIds
            .map((id) => String(id).trim())
            .filter((id) => /^\d+$/.test(id));
          if (ids.length) {
            exportParams.set("ids", ids.join(","));
          }
        }
        window.location.href = `/api/events/export/?${exportParams.toString()}`;
      });
    });
  };

  const renderDevices = async () => {
    const [devices, edgeNodesPayload, edgeAlertsPayload] = await Promise.all([
      apiFetch("/api/devices/"),
      apiFetch("/api/edge/nodes/").catch(() => ({ items: [] })),
      apiFetch("/api/edge/alerts/?limit=8").catch(() => ({ items: [] })),
    ]);
    const items = devices.items || [];
    pageState.devicesItems = items;
    const edgeItems = edgeNodesPayload.items || [];
    const edgeAlerts = edgeAlertsPayload.items || [];
    const tbody = document.getElementById("devices-table-body");
    const groupedView = document.getElementById("devices-grouped-view");
    const tableShell = document.querySelector(".devices-table-shell");
    const viewTableBtn = document.getElementById("devices-view-table");
    const viewGroupedBtn = document.getElementById("devices-view-grouped");
    const devicesPager = document.getElementById("devices-pagination");
    const devicesPrevBtn = document.getElementById("devices-page-prev");
    const devicesNextBtn = document.getElementById("devices-page-next");
    const devicesPageText = document.getElementById("devices-page-text");
    const edgeTbody = document.getElementById("edge-nodes-table-body");
    const edgeAlertsList = document.getElementById("edge-alerts-list");
    const deviceListCard = document.querySelector(".device-list-card");

    if (edgeTbody) {
      edgeTbody.innerHTML = "";
      if (!edgeItems.length) {
        edgeTbody.innerHTML = '<tr><td colspan="8">暂无数据</td></tr>';
      } else {
        edgeItems.forEach((item) => {
          const row = document.createElement("tr");
          const statusKey = item.status || item.status_raw || "offline";
          const statusLabel = statusLabels[statusKey] || statusKey || "--";
          const statusClass =
            statusKey === "online"
              ? "online"
              : statusKey === "stale"
                ? "stale"
                : statusKey === "fault"
                  ? "fault"
                  : "offline";
          const hostIp = [item.host, item.ip_address].filter(Boolean).join(" / ") || "--";
          const capabilities = Array.isArray(item.capabilities) && item.capabilities.length
            ? item.capabilities.join(", ")
            : "--";
          row.innerHTML = `
            <td>${item.node_id || "--"}</td>
            <td>${item.name || "--"}</td>
            <td>${hostIp}</td>
            <td>${item.runtime || "--"}</td>
            <td>${item.version || "--"}</td>
            <td><span class="status-dot ${statusClass}"></span>${statusLabel}</td>
            <td>${formatTime(item.last_seen)}</td>
            <td>${capabilities}</td>
          `;
          edgeTbody.appendChild(row);
        });
      }
    }

    if (edgeAlertsList) {
      edgeAlertsList.innerHTML = "";
      if (!edgeAlerts.length) {
        edgeAlertsList.innerHTML = "<li>暂无告警</li>";
      } else {
        const typeLabels = {
          fault: "节点故障",
          offline: "节点离线",
          stale: "心跳延迟",
          recovered: "恢复在线",
        };
        edgeAlerts.forEach((item) => {
          const li = document.createElement("li");
          li.className = "edge-alert-item";
          const statusKey = item.to_status || "offline";
          const statusClass =
            statusKey === "online"
              ? "online"
              : statusKey === "stale"
                ? "stale"
                : statusKey === "fault"
                  ? "fault"
                  : "offline";
          const title = typeLabels[item.alert_type] || item.alert_type || "状态变化";
          const message = item.message || `${item.node_name || item.node_id || "--"} ${title}`;
          li.innerHTML = `
            <span class="edge-alert-main"><span class="status-dot ${statusClass}"></span>${message}</span>
            <span class="edge-alert-meta">${formatTime(item.created_at)}</span>
          `;
          edgeAlertsList.appendChild(li);
        });
      }
    }

    if (!tbody) return;

    tbody.innerHTML = "";

    const buildDeviceActions = (item) => {
      const previewHref = `/devices/?device_id=${encodeURIComponent(item.device_id || item.id || "")}`;
      const actionParts = [
        `<a href="${previewHref}" class="link device-preview" data-id="${item.id}">预览</a>`,
      ];
      if (item.can_edit) {
        actionParts.push(`<a href="#" class="link device-edit" data-id="${item.id}">编辑</a>`);
      }
      if (item.can_delete) {
        actionParts.push(`<a href="#" class="link danger device-delete" data-id="${item.id}">删除</a>`);
      }
      return actionParts.join('<span class="link-sep">|</span>');
    };

    const devicesPageSize = 5;
    const devicesTotalPages = Math.max(1, Math.ceil(items.length / devicesPageSize));
    let devicesCurrentPage = Number(pageState.devicesPage || 1);
    if (!Number.isFinite(devicesCurrentPage) || devicesCurrentPage < 1) {
      devicesCurrentPage = 1;
    }
    if (devicesCurrentPage > devicesTotalPages) {
      devicesCurrentPage = devicesTotalPages;
    }
    pageState.devicesPage = devicesCurrentPage;
    const pageStart = (devicesCurrentPage - 1) * devicesPageSize;
    const pagedItems = items.slice(pageStart, pageStart + devicesPageSize);

    if (devicesPager) {
      devicesPager.classList.toggle("hidden", !items.length);
    }
    if (devicesPageText) {
      devicesPageText.textContent = `第 ${devicesCurrentPage} / ${devicesTotalPages} 页 · 每页 5 台`;
    }
    if (devicesPrevBtn) {
      devicesPrevBtn.disabled = devicesCurrentPage <= 1;
      devicesPrevBtn.onclick = () => {
        if ((pageState.devicesPage || 1) <= 1) return;
        pageState.devicesPage = Number(pageState.devicesPage || 1) - 1;
        void renderDevices();
      };
    }
    if (devicesNextBtn) {
      devicesNextBtn.disabled = devicesCurrentPage >= devicesTotalPages;
      devicesNextBtn.onclick = () => {
        const total = Math.max(
          1,
          Math.ceil((Array.isArray(pageState.devicesItems) ? pageState.devicesItems.length : 0) / devicesPageSize)
        );
        if ((pageState.devicesPage || 1) >= total) return;
        pageState.devicesPage = Number(pageState.devicesPage || 1) + 1;
        void renderDevices();
      };
    }

    if (!items.length) {
      tbody.innerHTML = '<tr><td colspan="7">暂无数据</td></tr>';
    } else {
      pagedItems.forEach((item) => {
        const row = document.createElement("tr");
        const statusLabel = statusLabels[item.status] || item.status || "--";
        const statusClass =
          item.status === "online" ? "online" : item.status === "fault" ? "fault" : "offline";
        const streamUrlText = item.stream_url || "--";
        row.innerHTML = `
          <td class="devices-col-id"><span class="device-id-pill">${escapeHtml(item.device_id || "--")}</span></td>
          <td class="devices-col-name">
            <span class="status-dot ${statusClass}"></span>
            <span class="device-name-text">${escapeHtml(item.name || "--")}</span>
          </td>
          <td class="devices-col-status"><span class="badge ${statusClass}">${escapeHtml(statusLabel)}</span></td>
          <td class="devices-col-region">${escapeHtml(item.region__name || "--")}</td>
          <td class="devices-col-police">${escapeHtml(item.police_type__name || "--")}</td>
          <td class="devices-col-stream">
            <span class="stream-url-text" title="${escapeHtml(streamUrlText)}">${escapeHtml(streamUrlText)}</span>
          </td>
          <td class="devices-col-actions">
            <div class="table-inline-actions">${buildDeviceActions(item)}</div>
          </td>
        `;
        tbody.appendChild(row);
      });
    }

    if (groupedView) {
      if (!items.length) {
        groupedView.innerHTML = '<div class="devices-grouped-empty">暂无数据</div>';
      } else {
        const groupMap = new Map();
        pagedItems.forEach((item) => {
          const regionName = item.region__name || "未分配辖区";
          const policeName = item.police_type__name || "未分配警种";
          const key = `${regionName}__${policeName}`;
          if (!groupMap.has(key)) {
            groupMap.set(key, {
              regionName,
              policeName,
              items: [],
            });
          }
          groupMap.get(key).items.push(item);
        });

        const groups = Array.from(groupMap.values()).sort(
          (a, b) =>
            a.regionName.localeCompare(b.regionName, "zh-Hans-CN") ||
            a.policeName.localeCompare(b.policeName, "zh-Hans-CN")
        );

        groupedView.innerHTML = groups
          .map((group) => {
            const cardsHtml = group.items
              .map((item) => {
                const statusLabel = statusLabels[item.status] || item.status || "--";
                const statusClass =
                  item.status === "online" ? "online" : item.status === "fault" ? "fault" : "offline";
                const streamUrlText = item.stream_url || "--";
                return `
                  <article class="device-card">
                    <div class="device-card-top">
                      <div class="device-card-name">
                        <span class="status-dot ${statusClass}"></span>
                        <span title="${escapeHtml(item.name || "--")}">${escapeHtml(item.name || "--")}</span>
                      </div>
                      <span class="badge ${statusClass}">${escapeHtml(statusLabel)}</span>
                    </div>
                    <div class="device-card-meta">
                      <div class="device-card-meta-row"><span class="label">编号</span><span class="value">${escapeHtml(item.device_id || "--")}</span></div>
                      <div class="device-card-meta-row device-card-meta-row-stream"><span class="label">地址</span><span class="value" title="${escapeHtml(streamUrlText)}">${escapeHtml(streamUrlText)}</span></div>
                    </div>
                    <div class="device-card-actions">${buildDeviceActions(item)}</div>
                  </article>
                `;
              })
              .join("");
            return `
              <section class="devices-group">
                <header class="devices-group-header">
                  <div class="devices-group-title">${escapeHtml(group.regionName)} · ${escapeHtml(group.policeName)}</div>
                  <div class="devices-group-count">${group.items.length} 台设备</div>
                </header>
                <div class="devices-group-grid">${cardsHtml}</div>
              </section>
            `;
          })
          .join("");
      }
    }

    const setDevicesViewMode = (mode) => {
      const useGrouped = mode === "grouped";
      if (tableShell) tableShell.classList.toggle("hidden", useGrouped);
      if (groupedView) groupedView.classList.toggle("hidden", !useGrouped);
      if (viewTableBtn) viewTableBtn.classList.toggle("active", !useGrouped);
      if (viewGroupedBtn) viewGroupedBtn.classList.toggle("active", useGrouped);
      try {
        window.localStorage.setItem("devices_view_mode", useGrouped ? "grouped" : "table");
      } catch (error) {
        console.debug(error);
      }
    };

    if (viewTableBtn && !viewTableBtn.dataset.bound) {
      viewTableBtn.dataset.bound = "1";
      viewTableBtn.addEventListener("click", () => {
        setDevicesViewMode("table");
      });
    }
    if (viewGroupedBtn && !viewGroupedBtn.dataset.bound) {
      viewGroupedBtn.dataset.bound = "1";
      viewGroupedBtn.addEventListener("click", () => {
        setDevicesViewMode("grouped");
      });
    }

    let preferredMode = "table";
    try {
      preferredMode = window.localStorage.getItem("devices_view_mode") || "table";
    } catch (error) {
      console.debug(error);
    }
    setDevicesViewMode(preferredMode === "grouped" ? "grouped" : "table");

    const player = document.getElementById("device-player");
    const mjpeg = document.getElementById("device-mjpeg");
    const tip = document.getElementById("device-player-tip");
    const title = document.getElementById("device-player-title");
    const devicePreviewUrl = (item) => sanitizeStreamUrl(item?.preview_url || item?.stream_url || "");
    const firstPlayable =
      items.find((item) => item.status === "online" && devicePreviewUrl(item)) ||
      items.find((item) => devicePreviewUrl(item));
    const params = new URLSearchParams(window.location.search);
    const targetDeviceId = params.get("device_id");
    const stickyDeviceId = String(pageState.devicesSelectedId || targetDeviceId || "").trim();
    const targetDevice = stickyDeviceId
      ? items.find(
          (item) =>
            String(item.device_id) === String(stickyDeviceId) ||
            String(item.id) === String(stickyDeviceId)
        )
      : null;
    const initialDevice = targetDevice || firstPlayable;
    const initialPreviewUrl = initialDevice ? devicePreviewUrl(initialDevice) : "";
    const desiredSelectedId = String(initialDevice?.device_id || initialDevice?.id || "").trim();
    const currentSelectedId = String(pageState.devicesSelectedId || "").trim();
    const currentPreviewUrl = String(pageState.devicesPreviewUrl || "").trim();
    if (initialDevice) {
      pageState.devicesSelectedId = desiredSelectedId;
    }
    if (title) {
      title.textContent = initialDevice
        ? `设备：${initialDevice.name || initialDevice.device_id || "未命名"}`
        : "未选择设备";
    }
    if (player) {
      if (currentSelectedId !== desiredSelectedId || currentPreviewUrl !== initialPreviewUrl || !player.currentSrc) {
        loadStream(player, mjpeg, initialPreviewUrl, tip);
        pageState.devicesPreviewUrl = initialPreviewUrl;
      }
    }

    if (deviceListCard && !deviceListCard.dataset.bound) {
      deviceListCard.dataset.bound = "1";
      deviceListCard.addEventListener("click", (event) => {
        const currentItems = Array.isArray(pageState.devicesItems) ? pageState.devicesItems : [];
        const previewTarget = event.target.closest(".device-preview");
        if (previewTarget) {
          event.preventDefault();
          const deviceId = previewTarget.dataset.id;
          const selected = currentItems.find((item) => String(item.id) === String(deviceId));
          const selectedDeviceId = String(selected?.device_id || selected?.id || "").trim();
          const selectedPreviewUrl = selected ? devicePreviewUrl(selected) : "";
          pageState.devicesSelectedId = selectedDeviceId;
          pageState.devicesPreviewUrl = selectedPreviewUrl;
          try {
            const nextUrl = new URL(window.location.href);
            if (selectedDeviceId) {
              nextUrl.searchParams.set("device_id", selectedDeviceId);
            } else {
              nextUrl.searchParams.delete("device_id");
            }
            window.history.replaceState({}, "", nextUrl.toString());
          } catch (error) {
            console.debug(error);
          }
          if (title) {
            title.textContent = selected
              ? `设备：${selected.name || selected.device_id || "未命名"}`
              : "未选择设备";
          }
          if (player) {
            loadStream(player, mjpeg, selectedPreviewUrl, tip);
          }
          return;
        }

        const editTarget = event.target.closest(".device-edit");
        if (editTarget) {
          event.preventDefault();
          const deviceId = editTarget.dataset.id;
          const selected = currentItems.find((item) => String(item.id) === String(deviceId));
          if (!selected) return;
          resetForm();
          setMode("edit");
          if (internalIdInput) internalIdInput.value = String(selected.id);
          loadSelectOptions({
            regionId: selected.region_id,
            regionName: selected.region__name,
            policeId: selected.police_type_id,
            policeName: selected.police_type__name,
          })
            .then(() => {
              document.getElementById("device-device-id").value = selected.device_id || "";
              document.getElementById("device-name").value = selected.name || "";
              document.getElementById("device-stream").value = selected.stream_url || "";
              document.getElementById("device-ip").value = selected.ip_address || "";
              document.getElementById("device-lon").value = selected.longitude || "";
              document.getElementById("device-lat").value = selected.latitude || "";
              if (statusSelect) {
                statusSelect.value = selected.status || selected.status_raw || "offline";
              }
            })
            .catch(console.error)
            .finally(() => {
              openModal();
            });
          return;
        }

        const deleteTarget = event.target.closest(".device-delete");
        if (!deleteTarget) return;
        event.preventDefault();
        const deviceId = deleteTarget.dataset.id;
        const selected = currentItems.find((item) => String(item.id) === String(deviceId));
        const name = selected ? selected.name || selected.device_id : "该设备";
        if (!window.confirm(`确认删除 ${name}？删除后相关告警与存储会一起删除。`)) {
          return;
        }

        deleteJson(`/api/devices/${deviceId}/`)
          .then(() => {
            renderDevices();
          })
          .catch((err) => {
            window.alert("删除失败，请稍后再试");
            console.error(err);
          });
      });
    }

    const addBtn = document.getElementById("device-add-btn");
    const modal = document.getElementById("device-modal");
    const modalClose = document.getElementById("device-modal-close");
    const modalCancel = document.getElementById("device-modal-cancel");
    const form = document.getElementById("device-form");
    const errorBox = document.getElementById("device-form-error");
    const modalTitle = document.getElementById("device-modal-title");
    const submitBtn = document.getElementById("device-form-submit");
    const internalIdInput = document.getElementById("device-internal-id");
    const regionSelect = document.getElementById("device-region");
    const policeSelect = document.getElementById("device-police");
    const statusSelect = document.getElementById("device-status");
    const regionAddBtn = document.getElementById("device-region-add");
    const policeAddBtn = document.getElementById("device-police-add");

    const closeModal = () => {
      if (!modal) return;
      modal.classList.add("hidden");
      if (errorBox) {
        errorBox.classList.add("hidden");
        errorBox.textContent = "";
      }
    };

    const openModal = () => {
      if (!modal) return;
      modal.classList.remove("hidden");
    };

    const resetForm = () => {
      if (form) form.reset();
      if (internalIdInput) internalIdInput.value = "";
      if (statusSelect) statusSelect.value = "offline";
      if (errorBox) {
        errorBox.classList.add("hidden");
        errorBox.textContent = "";
      }
    };

    const setMode = (mode) => {
      if (modalTitle) {
        modalTitle.textContent = mode === "edit" ? "编辑设备" : "添加设备";
      }
      if (submitBtn) {
        submitBtn.textContent = mode === "edit" ? "保存修改" : "保存";
      }
    };

    const loadSelectOptions = async (selected = {}) => {
      if (!regionSelect || !policeSelect) return;
      const deviceItems = Array.isArray(pageState.devicesItems) ? pageState.devicesItems : [];
      let regionItems = getDeviceTaxonomyOptions(deviceItems, "region_id", "region__name");
      let policeItems = getDeviceTaxonomyOptions(deviceItems, "police_type_id", "police_type__name");
      regionItems = ensureOptionPresent(regionItems, selected.regionId, selected.regionName);
      policeItems = ensureOptionPresent(policeItems, selected.policeId, selected.policeName);

      fillSelectFromOptions(regionSelect, regionItems, "请先在设备列表中配置辖区", selected.regionId);
      fillSelectFromOptions(policeSelect, policeItems, "请先在设备列表中配置警种", selected.policeId);
      bindSelectVisibleLimit(regionSelect, 5);
      bindSelectVisibleLimit(policeSelect, 5);
    };

    if (addBtn && !addBtn.dataset.bound) {
      addBtn.dataset.bound = "1";
      addBtn.addEventListener("click", () => {
        resetForm();
        setMode("add");
        loadSelectOptions().catch(console.error);
        openModal();
      });
    }

    if (regionAddBtn && !regionAddBtn.dataset.bound) {
      regionAddBtn.dataset.bound = "1";
      regionAddBtn.addEventListener("click", async () => {
        const name = window.prompt("请输入辖区名称");
        if (!name) return;
        const code = window.prompt("请输入辖区编码（可选）") || "";
        try {
          const res = await postJson("/api/regions/", { name: name.trim(), code: code.trim() });
          await loadSelectOptions({ regionId: res.id, regionName: res.name });
        } catch (err) {
          if (errorBox) {
            const code = err?.data?.error;
            if (code === "name_required") {
              errorBox.textContent = "请填写辖区名称";
            } else if (code === "name_exists") {
              errorBox.textContent = "辖区名称已存在，请更换名称";
            } else if (code === "invalid_json") {
              errorBox.textContent = "提交格式错误，请重试";
            } else {
              errorBox.textContent = "新增辖区失败，请检查网络或名称";
            }
            errorBox.classList.remove("hidden");
          }
          console.error(err);
        }
      });
    }

    if (policeAddBtn && !policeAddBtn.dataset.bound) {
      policeAddBtn.dataset.bound = "1";
      policeAddBtn.addEventListener("click", async () => {
        const name = window.prompt("请输入警种名称");
        if (!name) return;
        const code = window.prompt("请输入警种编码（可选）") || "";
        try {
          const res = await postJson("/api/police-types/", { name: name.trim(), code: code.trim() });
          await loadSelectOptions({ policeId: res.id, policeName: res.name });
        } catch (err) {
          if (errorBox) {
            const code = err?.data?.error;
            if (code === "name_required") {
              errorBox.textContent = "请填写警种名称";
            } else if (code === "name_exists") {
              errorBox.textContent = "警种名称已存在，请更换名称";
            } else if (code === "invalid_json") {
              errorBox.textContent = "提交格式错误，请重试";
            } else {
              errorBox.textContent = "新增警种失败，请检查网络或名称";
            }
            errorBox.classList.remove("hidden");
          }
          console.error(err);
        }
      });
    }

    if (modalClose && !modalClose.dataset.bound) {
      modalClose.dataset.bound = "1";
      modalClose.addEventListener("click", closeModal);
    }

    if (modalCancel && !modalCancel.dataset.bound) {
      modalCancel.dataset.bound = "1";
      modalCancel.addEventListener("click", closeModal);
    }

    if (modal && !modal.dataset.bound) {
      modal.dataset.bound = "1";
      modal.addEventListener("click", (event) => {
        if (event.target === modal) closeModal();
      });
    }

    if (form && !form.dataset.bound) {
      form.dataset.bound = "1";
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        const editId = internalIdInput ? internalIdInput.value.trim() : "";
        const payload = {
          device_id: document.getElementById("device-device-id").value.trim(),
          name: document.getElementById("device-name").value.trim(),
          region_id: regionSelect ? regionSelect.value : "",
          police_type_id: policeSelect ? policeSelect.value : "",
          stream_url: document.getElementById("device-stream").value.trim(),
          ip_address: document.getElementById("device-ip").value.trim(),
          longitude: document.getElementById("device-lon").value.trim(),
          latitude: document.getElementById("device-lat").value.trim(),
          status: statusSelect ? statusSelect.value : "offline",
        };

        if (!payload.device_id || !payload.name || !payload.region_id || !payload.police_type_id) {
          if (errorBox) {
            errorBox.textContent = "请填写设备编号、名称、辖区与警种";
            errorBox.classList.remove("hidden");
          }
          return;
        }

        const request = editId
          ? putJson(`/api/devices/${editId}/`, payload)
          : postJson("/api/devices/", payload);

        request
          .then(() => {
            closeModal();
            renderDevices();
          })
          .catch((err) => {
            if (errorBox) {
              const code = err?.data?.error;
              if (code === "device_id_exists") {
                errorBox.textContent = "保存失败，设备编号已存在";
              } else if (code === "missing_fields") {
                errorBox.textContent = "请填写设备编号、名称、辖区与警种";
              } else if (code === "invalid_region_or_police") {
                errorBox.textContent = "辖区或警种无效，请重新选择";
              } else if (code === "invalid_json") {
                errorBox.textContent = "提交格式错误，请重试";
              } else if (code === "fixed_device_preset_enabled") {
                errorBox.textContent = "当前设备列表已锁定为固定四台设备，仅支持编辑现有设备";
              } else {
                errorBox.textContent = editId ? "保存修改失败，请检查输入" : "保存失败，请检查输入";
              }
              errorBox.classList.remove("hidden");
            }
            console.error(err);
          });
      });
    }
  };

  const renderAlerts = async () => {
    const params = new URLSearchParams(window.location.search);
    if (!params.get("page_size")) {
      params.set("page_size", "500");
    }
    const events = await apiFetch(`/api/events/?${params.toString()}`);
    const items = events.items || [];
    const targetDeviceId = (params.get("device_id") || "").trim();
    let selectedId = null;
    const runtimeScopeLabels = {
      traffic: "交通",
      environment: "环境",
      personnel: "人员",
    };
    const runtimeStatusLabels = {
      online: "在线",
      stale: "延迟",
      offline: "离线",
      unknown: "未知",
    };

    const list = document.getElementById("alerts-live-list");
    if (list) {
      list.innerHTML = "";
      if (!items.length) {
        list.innerHTML = "<li>暂无数据</li>";
      } else {
        items.slice(0, 5).forEach((item) => {
          const typeLabel = typeLabels[item.event_type] || item.event_type;
          const levelLabel = levelLabels[item.level] || item.level;
          const li = document.createElement("li");
          const objectLabel = item.object_label || "未知";
          const extra = item.extra && typeof item.extra === "object" ? item.extra : {};
          const isRuntimeAlert = !!extra.runtime_alert;
          const runtimeScopeKey = String(extra.runtime_scope || "").trim().toLowerCase();
          const runtimeStatusKey = String(extra.runtime_status || "").trim().toLowerCase();
          const runtimeScope = runtimeScopeLabels[runtimeScopeKey] || runtimeScopeKey || "--";
          const runtimeStatus = runtimeStatusLabels[runtimeStatusKey] || runtimeStatusKey || "--";
          const runtimeRecovered = !!extra.runtime_recovered;
          const identityText = extra.identity_id ? ` - ${extra.identity_id}` : "";
          const listType = isRuntimeAlert ? "运行态告警" : typeLabel;
          const runtimeText = isRuntimeAlert
            ? ` · ${runtimeScope} / ${runtimeStatus}${runtimeRecovered ? " / 恢复" : ""}`
            : "";
          if (isRuntimeAlert) {
            const badge = document.createElement("span");
            badge.className = "alert-runtime-pill";
            badge.textContent = "运行态";
            li.appendChild(badge);
          }
          const text = document.createElement("span");
          text.className = "alert-item-text";
          text.textContent = `${levelLabel} - ${listType} - ${item.device__name || "--"} - ${objectLabel}${identityText}${runtimeText}`;
          li.appendChild(text);
          li.dataset.id = item.id;
          li.classList.add("alert-item");
          if (isRuntimeAlert) li.classList.add("runtime");
          list.appendChild(li);
        });
      }
    }

    const tbody = document.getElementById("alerts-table-body");
    const pageText = document.getElementById("alerts-page");
    const prevBtn = document.getElementById("alerts-prev");
    const nextBtn = document.getElementById("alerts-next");
    const selectAll = document.getElementById("alerts-select-all");
    const deleteSelected = document.getElementById("alerts-delete-selected");
    if (!tbody) return;

    const pageSize = 12;
    let currentPage = pageState.alerts || 1;

    const renderAlertPage = () => {
      tbody.innerHTML = "";
      if (selectAll) selectAll.checked = false;
      const totalPages = Math.max(1, Math.ceil(items.length / pageSize));
      if (currentPage > totalPages) currentPage = totalPages;
      pageState.alerts = currentPage;
      const start = (currentPage - 1) * pageSize;
      const pageItems = items.slice(start, start + pageSize);
      pageState.alertCurrentIds = pageItems.map((item) => item.id);

      if (!pageItems.length) {
        tbody.innerHTML = '<tr><td colspan="12">暂无数据</td></tr>';
      } else {
        pageItems.forEach((item) => {
          const row = document.createElement("tr");
          const rawTypeLabel = typeLabels[item.event_type] || item.event_type;
          const levelLabel = levelLabels[item.level] || item.level;
          const statusText = item.is_false_alarm ? "误报" : item.acknowledged ? "已确认" : "待处理";
          const objectLabel = item.object_label || "未知";
          const confidenceValue =
            item.object_confidence !== null && item.object_confidence !== undefined
              ? item.object_confidence
              : item.confidence;
          const confidenceText = formatConfidence(confidenceValue);
          const extra = item.extra && typeof item.extra === "object" ? item.extra : {};
          const behaviorSource = item.behavior_label || extra.behavior_label || "";
          const behaviorLabel = /^\?+$/.test(String(behaviorSource).trim())
            ? ""
            : behaviorSource;
          const isRuntimeAlert = !!extra.runtime_alert;
          const runtimeScopeKey = String(extra.runtime_scope || "").trim().toLowerCase();
          const runtimeStatusKey = String(extra.runtime_status || "").trim().toLowerCase();
          const runtimePrevKey = String(extra.runtime_prev_status || "").trim().toLowerCase();
          const runtimeRecovered = !!extra.runtime_recovered;
          const runtimeScope = runtimeScopeLabels[runtimeScopeKey] || runtimeScopeKey || "--";
          const runtimeStatus = runtimeStatusLabels[runtimeStatusKey] || runtimeStatusKey || "--";
          const runtimePrev = runtimeStatusLabels[runtimePrevKey] || runtimePrevKey || "--";
          const typeLabel = isRuntimeAlert ? "运行态告警" : rawTypeLabel;
          const runtimeText = isRuntimeAlert
            ? `${runtimeScope} · ${runtimeStatus}${
                runtimePrev !== "--" ? `（前序 ${runtimePrev}）` : ""
              }${runtimeRecovered ? " · 已恢复" : ""}`
            : "--";
          const runtimeClass =
            runtimeStatusKey === "online"
              ? "status-online"
              : runtimeStatusKey === "stale"
                ? "status-stale"
                : runtimeStatusKey === "offline"
                  ? "status-offline"
                  : "";
          const identityId = extra.identity_id || extra.track_id || "--";
          const fusedRaw =
            extra.fused_score !== null && extra.fused_score !== undefined
              ? extra.fused_score
              : confidenceValue;
          const fusedScore = Number.isFinite(Number(fusedRaw))
            ? Number(fusedRaw).toFixed(2)
            : "--";
          const behaviorText = isRuntimeAlert
            ? behaviorLabel || "运行态监测"
            : behaviorLabel || rawTypeLabel || "--";
          row.innerHTML = `
            <td><input type="checkbox" class="alert-row-check" value="${item.id}" /></td>
            <td>${formatTime(item.occurred_at)}</td>
            <td>${typeLabel}</td>
            <td>${levelLabel}</td>
            <td>${objectLabel}${confidenceText !== "--" ? ` (${confidenceText})` : ""}</td>
            <td>${behaviorText}</td>
            <td><span class="alert-runtime-text ${runtimeClass}">${runtimeText}</span></td>
            <td>${identityId}</td>
            <td>${fusedScore}</td>
            <td>${item.device__name || "--"}</td>
            <td>${statusText}</td>
            <td><a href="#" class="link alert-delete" data-id="${item.id}">删除</a></td>
          `;
          row.dataset.id = item.id;
          row.classList.add("alert-row");
          if (isRuntimeAlert) row.classList.add("runtime");
          tbody.appendChild(row);
        });
      }

      if (pageText) pageText.textContent = `第 ${currentPage} / ${totalPages} 页`;
      if (prevBtn) prevBtn.disabled = currentPage <= 1;
      if (nextBtn) nextBtn.disabled = currentPage >= totalPages;
    };

    renderAlertPage();

    const deviceEl = document.getElementById("alert-device");
    const typeEl = document.getElementById("alert-type");
    const levelEl = document.getElementById("alert-level");
    const objectEl = document.getElementById("alert-object");
    const confidenceEl = document.getElementById("alert-confidence");
    const behaviorEl = document.getElementById("alert-behavior");
    const identityEl = document.getElementById("alert-identity");
    const fusedScoreEl = document.getElementById("alert-fused-score");
    const timeEl = document.getElementById("alert-time");
    const statusEl = document.getElementById("alert-status");
    const runtimeMetaEl = document.getElementById("alert-runtime-meta");
    const runtimeScopeEl = document.getElementById("alert-runtime-scope");
    const runtimeStatusEl = document.getElementById("alert-runtime-status");
    const runtimePrevStatusEl = document.getElementById("alert-runtime-prev-status");
    const runtimeSourceEl = document.getElementById("alert-runtime-source");
    const runtimeRecoveredEl = document.getElementById("alert-runtime-recovered");
    const runtimeSahiMetaEl = document.getElementById("alert-runtime-sahi-meta");
    const runtimeSahiStateEl = document.getElementById("alert-runtime-sahi-state");
    const runtimeSahiParamsEl = document.getElementById("alert-runtime-sahi-params");
    const runtimeSahiSourceEl = document.getElementById("alert-runtime-sahi-source");
    const runtimeSahiReasonEl = document.getElementById("alert-runtime-sahi-reason");
    const ocrMetaEl = document.getElementById("alert-ocr-meta");
    const ocrRawEl = document.getElementById("alert-ocr-raw");
    const ocrCalEl = document.getElementById("alert-ocr-cal");
    const ocrFinalEl = document.getElementById("alert-ocr-final");
    const ocrGateEl = document.getElementById("alert-ocr-gate");
    const ocrRecalEl = document.getElementById("alert-ocr-recal");
    const ocrQualityEl = document.getElementById("alert-ocr-quality");
    const runtimeJumpBtn = document.getElementById("alert-runtime-jump");
    const snapEl = document.getElementById("alert-snapshot");
    const snapTip = document.getElementById("alert-snapshot-tip");
    const btnConfirm = document.getElementById("btn-confirm");
    const btnFalse = document.getElementById("btn-false");
    const feedbackScopeEl = document.getElementById("feedback-scope");
    const feedbackWindowEl = document.getElementById("feedback-window");
    const feedbackMinCountEl = document.getElementById("feedback-min-count");
    const feedbackSummaryEl = document.getElementById("feedback-summary");
    const feedbackBody = document.getElementById("feedback-table-body");
    const btnFeedbackView = document.getElementById("btn-feedback-view");
    const btnFeedbackApply = document.getElementById("btn-feedback-apply");

    const feedbackWindowLabels = {
      "24h": "最近 24 小时",
      "72h": "最近 72 小时",
      "7d": "最近 7 天",
    };
    const runtimeScopeRoutes = {
      traffic: "/traffic/",
      environment: "/environment/",
      personnel: "/personnel/",
    };

    const getFeedbackParams = () => {
      const scope = (feedbackScopeEl && feedbackScopeEl.value) || "all";
      const windowVal = (feedbackWindowEl && feedbackWindowEl.value) || "24h";
      const minCount = Math.max(
        1,
        Math.min(1000, parseInt((feedbackMinCountEl && feedbackMinCountEl.value) || "8", 10) || 8)
      );
      const params = new URLSearchParams();
      params.set("scope", scope);
      params.set("window", windowVal);
      params.set("min_count", String(minCount));
      if (targetDeviceId) {
        params.set("device_id", targetDeviceId);
      }
      return {
        params,
        payload: {
          scope,
          window: windowVal,
          min_count: minCount,
          device_id: targetDeviceId || "",
        },
      };
    };

    const renderFeedback = (payload, prefixText = "") => {
      if (!feedbackBody || !feedbackSummaryEl) return;
      const rows = payload?.items || [];
      const summary = payload?.summary || {};
      const recCount = Number(payload?.recommendation_count || 0);
      const windowKey = payload?.window || ((feedbackWindowEl && feedbackWindowEl.value) || "24h");
      const windowText = feedbackWindowLabels[windowKey] || windowKey;
      const baseSummary = `${windowText}：总事件 ${summary.total_events || 0}，已处理 ${
        summary.handled_events || 0
      }，误报 ${summary.false_alarm_events || 0}，误报率 ${
        summary.false_alarm_rate_pct || 0
      }%，建议 ${recCount} 项`;
      feedbackSummaryEl.textContent = prefixText ? `${prefixText}。${baseSummary}` : baseSummary;

      feedbackBody.innerHTML = "";
      if (!rows.length) {
        feedbackBody.innerHTML = '<tr><td colspan="7">暂无建议</td></tr>';
        return;
      }

      rows.forEach((row) => {
        const tr = document.createElement("tr");
        const rec = row.recommendation || null;
        let recText = "无";
        if (rec && rec.scope && rec.key) {
          const delta = Number(rec.delta || 0);
          const arrow = delta > 0 ? "↑" : delta < 0 ? "↓" : "=";
          recText = `${rec.scope}.${rec.key}: ${rec.current_value} ${arrow} ${rec.suggested_value}`;
        }
        tr.innerHTML = `
          <td>${typeLabels[row.event_type] || row.event_type || "--"}</td>
          <td>${row.total || 0}</td>
          <td>${row.handled || 0}</td>
          <td>${row.false_alarm || 0}</td>
          <td>${row.false_alarm_rate_pct || 0}%</td>
          <td>${row.avg_confidence || 0}</td>
          <td>${recText}</td>
        `;
        feedbackBody.appendChild(tr);
      });
    };

    const loadFeedbackStats = async (prefixText = "") => {
      if (!feedbackBody) return;
      const { params } = getFeedbackParams();
      const data = await apiFetch(`/api/feedback/stats/?${params.toString()}`);
      renderFeedback(data, prefixText);
    };

    const formatFusedScore = (value) => {
      const num = Number(value);
      if (!Number.isFinite(num)) return "--";
      return num.toFixed(2);
    };
    const hasOwn = (obj, key) => !!obj && Object.prototype.hasOwnProperty.call(obj, key);
    const pickFirst = (...values) => {
      for (const value of values) {
        if (value === undefined || value === null) continue;
        if (typeof value === "string" && !value.trim()) continue;
        return value;
      }
      return undefined;
    };
    const toFixedOrDash = (value, digits = 2) => {
      const num = Number(value);
      return Number.isFinite(num) ? num.toFixed(digits) : "--";
    };
    const intOrDash = (value) => {
      const num = Number(value);
      return Number.isFinite(num) ? String(Math.max(0, Math.round(num))) : "--";
    };
    const toBoolOrNull = (value) => {
      if (value === undefined || value === null) return null;
      if (typeof value === "boolean") return value;
      if (typeof value === "number") return value !== 0;
      if (typeof value === "string") {
        const key = value.trim().toLowerCase();
        if (!key) return null;
        if (["1", "true", "yes", "on"].includes(key)) return true;
        if (["0", "false", "no", "off"].includes(key)) return false;
      }
      return Boolean(value);
    };
    const boolText = (value) => (value === null ? "--" : value ? "ON" : "OFF");
    const sourceText = (value) => {
      const key = String(value || "").trim().toLowerCase();
      if (!key) return "--";
      if (key === "event") return "运行";
      if (key === "config") return "配置";
      return key;
    };

    const applyDetail = (item) => {
      if (!item) return;
      selectedId = item.id;
      const extra = item.extra && typeof item.extra === "object" ? item.extra : {};
      const isRuntimeAlert = !!extra.runtime_alert;
      const runtimeScopeKey = String(extra.runtime_scope || "").trim().toLowerCase();
      const runtimeStatusKey = String(extra.runtime_status || "").trim().toLowerCase();
      const runtimePrevKey = String(extra.runtime_prev_status || "").trim().toLowerCase();
      const runtimeScope = runtimeScopeLabels[runtimeScopeKey] || runtimeScopeKey || "--";
      const runtimeStatus = runtimeStatusLabels[runtimeStatusKey] || runtimeStatusKey || "--";
      const runtimePrev = runtimeStatusLabels[runtimePrevKey] || runtimePrevKey || "--";
      const runtimeSource = String(extra.runtime_source || "--");
      const runtimeRecovered = !!extra.runtime_recovered;
      const runtimeSnapshot =
        extra.runtime_snapshot && typeof extra.runtime_snapshot === "object" ? extra.runtime_snapshot : {};
      const detailExtra = Object.keys(runtimeSnapshot).length ? runtimeSnapshot : extra;
      if (deviceEl) deviceEl.textContent = item.device__name || "--";
      if (typeEl) {
        typeEl.textContent = isRuntimeAlert
          ? "运行态告警"
          : typeLabels[item.event_type] || item.event_type || "--";
      }
      if (levelEl) levelEl.textContent = levelLabels[item.level] || item.level || "--";
      if (objectEl) objectEl.textContent = item.object_label || "未知";
      const detailConfidence =
        item.object_confidence !== null && item.object_confidence !== undefined
          ? item.object_confidence
          : item.confidence;
      if (confidenceEl) confidenceEl.textContent = formatConfidence(detailConfidence);
      if (behaviorEl) {
        const behaviorSource =
          item.behavior_label ||
          extra.behavior_label ||
          (extra.drone_auto_alert ? "无人机视角识别" : "");
        const behaviorRaw = /^\?+$/.test(String(behaviorSource).trim()) ? "" : behaviorSource;
        const behaviorText =
          isRuntimeAlert && !behaviorRaw
            ? "运行态监测"
            : behaviorRaw || (typeLabels[item.event_type] || item.event_type || "--");
        behaviorEl.textContent = behaviorText;
      }
      if (identityEl) identityEl.textContent = extra.identity_id || extra.track_id || "--";
      if (fusedScoreEl) {
        const fusedRaw =
          extra.fused_score !== null && extra.fused_score !== undefined
            ? extra.fused_score
            : detailConfidence;
        fusedScoreEl.textContent = formatFusedScore(fusedRaw);
      }
      if (timeEl) timeEl.textContent = formatTime(item.occurred_at);
      const statusText = item.is_false_alarm ? "误报" : item.acknowledged ? "已确认" : "待处理";
      if (statusEl) statusEl.textContent = statusText;

      if (runtimeMetaEl) {
        if (isRuntimeAlert) {
          runtimeMetaEl.classList.remove("hidden");
        } else {
          runtimeMetaEl.classList.add("hidden");
        }
      }
      if (runtimeScopeEl) runtimeScopeEl.textContent = runtimeScope;
      if (runtimePrevStatusEl) runtimePrevStatusEl.textContent = runtimePrev;
      if (runtimeSourceEl) runtimeSourceEl.textContent = runtimeSource;
      if (runtimeRecoveredEl) runtimeRecoveredEl.textContent = runtimeRecovered ? "是" : "否";
      if (runtimeStatusEl) {
        runtimeStatusEl.textContent = runtimeStatus;
        runtimeStatusEl.classList.remove("status-online", "status-stale", "status-offline");
        if (runtimeStatusKey === "online") runtimeStatusEl.classList.add("status-online");
        if (runtimeStatusKey === "stale") runtimeStatusEl.classList.add("status-stale");
        if (runtimeStatusKey === "offline") runtimeStatusEl.classList.add("status-offline");
      }

      const hasSahiMeta = [
        "sahi_enabled",
        "sahi_enabled_runtime",
        "sahi_enabled_configured",
        "sahi_source",
        "sahi_slice_height",
        "sahi_slice_width",
        "sahi_slice_height_runtime",
        "sahi_slice_width_runtime",
        "sahi_overlap_height_ratio",
        "sahi_overlap_width_ratio",
        "sahi_overlap_height_ratio_runtime",
        "sahi_overlap_width_ratio_runtime",
        "sahi_disabled_reason",
      ].some((key) => hasOwn(detailExtra, key) || hasOwn(extra, key));
      if (runtimeSahiMetaEl) {
        runtimeSahiMetaEl.classList.toggle("hidden", !hasSahiMeta);
      }
      if (hasSahiMeta) {
        const sahiConfigured = toBoolOrNull(
          pickFirst(detailExtra.sahi_enabled_configured, extra.sahi_enabled_configured)
        );
        const sahiRuntime = toBoolOrNull(
          pickFirst(
            detailExtra.sahi_enabled_runtime,
            detailExtra.sahi_enabled,
            extra.sahi_enabled_runtime,
            extra.sahi_enabled
          )
        );
        let sahiState = "--";
        if (sahiConfigured !== null || sahiRuntime !== null) {
          sahiState = `配置 ${boolText(sahiConfigured)} · 运行 ${boolText(sahiRuntime)}`;
          if (sahiConfigured === null && sahiRuntime !== null) {
            sahiState = `运行 ${boolText(sahiRuntime)}`;
          }
        }
        const sahiH = intOrDash(
          pickFirst(
            detailExtra.sahi_slice_height_runtime,
            detailExtra.sahi_slice_height,
            extra.sahi_slice_height_runtime,
            extra.sahi_slice_height
          )
        );
        const sahiW = intOrDash(
          pickFirst(
            detailExtra.sahi_slice_width_runtime,
            detailExtra.sahi_slice_width,
            extra.sahi_slice_width_runtime,
            extra.sahi_slice_width
          )
        );
        const sahiOvH = toFixedOrDash(
          pickFirst(
            detailExtra.sahi_overlap_height_ratio_runtime,
            detailExtra.sahi_overlap_height_ratio,
            extra.sahi_overlap_height_ratio_runtime,
            extra.sahi_overlap_height_ratio
          ),
          2
        );
        const sahiOvW = toFixedOrDash(
          pickFirst(
            detailExtra.sahi_overlap_width_ratio_runtime,
            detailExtra.sahi_overlap_width_ratio,
            extra.sahi_overlap_width_ratio_runtime,
            extra.sahi_overlap_width_ratio
          ),
          2
        );
        const sahiSource = sourceText(pickFirst(detailExtra.sahi_source, extra.sahi_source));
        const sahiReasonRaw = String(
          pickFirst(detailExtra.sahi_disabled_reason, extra.sahi_disabled_reason) || ""
        ).trim();
        if (runtimeSahiStateEl) runtimeSahiStateEl.textContent = sahiState;
        if (runtimeSahiParamsEl) {
          runtimeSahiParamsEl.textContent = `slice ${sahiH}x${sahiW} · ov ${sahiOvH}/${sahiOvW}`;
        }
        if (runtimeSahiSourceEl) runtimeSahiSourceEl.textContent = sahiSource;
        if (runtimeSahiReasonEl) runtimeSahiReasonEl.textContent = sahiReasonRaw || "--";
      }

      const hasOcrMeta = [
        "ocr_conf_raw",
        "ocr_conf_raw_last",
        "ocr_conf_calibrated",
        "ocr_conf_calibrated_last",
        "ocr_conf_final",
        "ocr_conf_final_last",
        "ocr_conf_gate",
        "ocr_conf_gate_runtime",
        "ocr_recalibrate_enabled",
        "ocr_recalibrate_enabled_runtime",
        "ocr_recalibration_enabled",
        "ocr_recalibrate_source",
        "ocr_recalibration_quality",
        "ocr_recalibration_quality_last",
        "ocr_recalibration_min_quality",
        "ocr_recalibration_min_quality_runtime",
      ].some((key) => hasOwn(detailExtra, key) || hasOwn(extra, key));
      if (ocrMetaEl) {
        ocrMetaEl.classList.toggle("hidden", !hasOcrMeta);
      }
      if (hasOcrMeta) {
        const ocrRaw = toFixedOrDash(
          pickFirst(detailExtra.ocr_conf_raw, detailExtra.ocr_conf_raw_last, extra.ocr_conf_raw, extra.ocr_conf_raw_last),
          2
        );
        const ocrCal = toFixedOrDash(
          pickFirst(
            detailExtra.ocr_conf_calibrated,
            detailExtra.ocr_conf_calibrated_last,
            extra.ocr_conf_calibrated,
            extra.ocr_conf_calibrated_last
          ),
          2
        );
        const ocrFinal = toFixedOrDash(
          pickFirst(
            detailExtra.ocr_conf_final,
            detailExtra.ocr_conf_final_last,
            extra.ocr_conf_final,
            extra.ocr_conf_final_last
          ),
          2
        );
        const ocrGate = toFixedOrDash(
          pickFirst(
            detailExtra.ocr_conf_gate,
            detailExtra.ocr_conf_gate_runtime,
            extra.ocr_conf_gate,
            extra.ocr_conf_gate_runtime
          ),
          2
        );
        const ocrRecal = toBoolOrNull(
          pickFirst(
            detailExtra.ocr_recalibrate_enabled_runtime,
            detailExtra.ocr_recalibrate_enabled,
            detailExtra.ocr_recalibration_enabled,
            extra.ocr_recalibrate_enabled_runtime,
            extra.ocr_recalibrate_enabled,
            extra.ocr_recalibration_enabled
          )
        );
        const ocrRecalSource = sourceText(
          pickFirst(detailExtra.ocr_recalibrate_source, extra.ocr_recalibrate_source)
        );
        const ocrQuality = toFixedOrDash(
          pickFirst(
            detailExtra.ocr_recalibration_quality,
            detailExtra.ocr_recalibration_quality_last,
            extra.ocr_recalibration_quality,
            extra.ocr_recalibration_quality_last
          ),
          2
        );
        const ocrMinQuality = toFixedOrDash(
          pickFirst(
            detailExtra.ocr_recalibration_min_quality,
            detailExtra.ocr_recalibration_min_quality_runtime,
            extra.ocr_recalibration_min_quality,
            extra.ocr_recalibration_min_quality_runtime
          ),
          2
        );
        let recalText = boolText(ocrRecal);
        if (ocrRecalSource !== "--") {
          recalText = `${recalText}（${ocrRecalSource}）`;
        }
        if (ocrRawEl) ocrRawEl.textContent = ocrRaw;
        if (ocrCalEl) ocrCalEl.textContent = ocrCal;
        if (ocrFinalEl) ocrFinalEl.textContent = ocrFinal;
        if (ocrGateEl) ocrGateEl.textContent = ocrGate;
        if (ocrRecalEl) ocrRecalEl.textContent = recalText;
        if (ocrQualityEl) ocrQualityEl.textContent = `${ocrQuality}/${ocrMinQuality}`;
      }

      if (runtimeJumpBtn) {
        const targetUrl = runtimeScopeRoutes[runtimeScopeKey] || "";
        if (isRuntimeAlert && targetUrl) {
          runtimeJumpBtn.classList.remove("hidden");
          runtimeJumpBtn.href = targetUrl;
          runtimeJumpBtn.textContent = `前往${runtimeScope}模块`;
        } else {
          runtimeJumpBtn.classList.add("hidden");
          runtimeJumpBtn.href = "/alerts/";
          runtimeJumpBtn.textContent = "跳转模块";
        }
      }

      if (snapEl && snapTip) {
        if (item.snapshot_url) {
          snapEl.src = item.snapshot_url;
          snapEl.style.display = "block";
          snapTip.style.display = "none";
        } else {
          snapEl.removeAttribute("src");
          snapEl.style.display = "none";
          snapTip.style.display = "flex";
        }
      }
    };

    if (items.length) {
      applyDetail(items[0]);
    }

    if (list) {
      list.addEventListener("click", (event) => {
        const target = event.target.closest(".alert-item");
        if (!target) return;
        const id = target.dataset.id;
        const item = items.find((it) => String(it.id) === String(id));
        applyDetail(item);
      });
    }

    if (tbody) {
      tbody.addEventListener("click", (event) => {
        const deleteBtn = event.target.closest(".alert-delete");
        if (deleteBtn) {
          event.preventDefault();
          const id = deleteBtn.dataset.id;
          if (id && window.confirm("确认删除该告警记录吗？")) {
            postJson("/api/events/batch/", { action: "delete", ids: [id] })
              .then(() => renderAlerts())
              .catch(console.error);
          }
          return;
        }
        if (event.target.classList.contains("alert-row-check")) {
          return;
        }
        const target = event.target.closest(".alert-row");
        if (!target) return;
        const id = target.dataset.id;
        const item = items.find((it) => String(it.id) === String(id));
        applyDetail(item);
      });
    }

    if (prevBtn && !prevBtn.dataset.bound) {
      prevBtn.dataset.bound = "1";
      prevBtn.addEventListener("click", () => {
        if (currentPage > 1) {
          currentPage -= 1;
          pageState.alerts = currentPage;
          renderAlertPage();
        }
      });
    }

    if (nextBtn && !nextBtn.dataset.bound) {
      nextBtn.dataset.bound = "1";
      nextBtn.addEventListener("click", () => {
        currentPage += 1;
        pageState.alerts = currentPage;
        renderAlertPage();
      });
    }

    if (selectAll && !selectAll.dataset.bound) {
      selectAll.dataset.bound = "1";
      selectAll.addEventListener("change", () => {
        const checks = tbody.querySelectorAll(".alert-row-check");
        checks.forEach((el) => {
          el.checked = selectAll.checked;
        });
      });
    }

    if (deleteSelected && !deleteSelected.dataset.bound) {
      deleteSelected.dataset.bound = "1";
      deleteSelected.addEventListener("click", () => {
        const selected = Array.from(tbody.querySelectorAll(".alert-row-check:checked")).map(
          (el) => el.value
        );
        if (!selected.length) {
          alert("请先选择要删除的告警记录");
          return;
        }
        if (!window.confirm(`确认删除选中的 ${selected.length} 条告警记录吗？`)) return;
        postJson("/api/events/batch/", { action: "delete", ids: selected })
          .then(() => renderAlerts())
          .catch(console.error);
      });
    }

    const resolveEvent = async (action) => {
      if (!selectedId) return;
      await postJson(`/api/events/${selectedId}/resolve/`, { action });
      await renderAlerts();
    };

    if (btnConfirm) {
      btnConfirm.onclick = () => resolveEvent("confirm");
    }
    if (btnFalse) {
      btnFalse.onclick = () => resolveEvent("false");
    }
    if (btnFeedbackView) {
      btnFeedbackView.onclick = async () => {
        try {
          await loadFeedbackStats();
        } catch (err) {
          if (feedbackSummaryEl) feedbackSummaryEl.textContent = "加载建议失败，请稍后重试";
          console.error(err);
        }
      };
    }
    if (btnFeedbackApply) {
      btnFeedbackApply.onclick = async () => {
        const { payload } = getFeedbackParams();
        if (!window.confirm("将根据误报统计自动调整阈值配置，是否继续？")) {
          return;
        }
        try {
          const res = await postJson("/api/worker-config/apply-feedback/", payload);
          const applied = Number(res.applied_count || 0);
          const skipped = Number(res.skipped_count || 0);
          await loadFeedbackStats(`已应用 ${applied} 项，跳过 ${skipped} 项`);
        } catch (err) {
          const code = err?.data?.error;
          if (code === "forbidden") {
            alert("仅管理员可执行一键应用");
          } else {
            alert("一键应用失败，请稍后重试");
          }
          console.error(err);
        }
      };
    }
    if (feedbackBody) {
      try {
        await loadFeedbackStats();
      } catch (err) {
        if (feedbackSummaryEl) feedbackSummaryEl.textContent = "加载建议失败，请稍后重试";
        console.error(err);
      }
    }
  };

  const renderStorage = async () => {
    const recordings = await apiFetch("/api/recordings/?page=1&page_size=50");
    const items = recordings.items || [];
    const keyCount = typeof recordings.key_count === "number"
      ? recordings.key_count
      : items.filter((item) => item.is_key).length;
    const totalCount = typeof recordings.total === "number" ? recordings.total : items.length;

    const keyMetric = document.getElementById("storage-key-count");
    const usageMetric = document.getElementById("storage-usage");
    const usageDesc = document.getElementById("storage-usage-desc");
    const cleanupStatus = document.getElementById("storage-cleanup-status");
    const cleanupDesc = document.getElementById("storage-cleanup-desc");
    const copyPolicy = document.getElementById("storage-copy-policy");
    const copyDesc = document.getElementById("storage-copy-desc");

    const applyMetrics = (payload) => {
      const payloadItems = payload?.items || [];
      const payloadKeyCount = typeof payload.key_count === "number"
        ? payload.key_count
        : payloadItems.filter((item) => item.is_key).length;
      const payloadTotal = typeof payload.total === "number" ? payload.total : payloadItems.length;

      if (keyMetric) keyMetric.textContent = String(payloadKeyCount);
      if (usageMetric) {
        if (Number.isFinite(payload.storage_usage_percent)) {
          usageMetric.textContent = `${payload.storage_usage_percent}%`;
        } else {
          usageMetric.textContent = `共 ${payloadTotal} 条记录`;
        }
      }
      if (usageDesc) {
        const totalGb = payload.storage_total_gb;
        const usedGb = payload.storage_used_gb;
        const freeGb = payload.storage_free_gb;
        const mediaMb = payload.media_used_mb;
        if (totalGb) {
          usageDesc.textContent = `磁盘已用 ${usedGb}GB / 总 ${totalGb}GB（可用 ${freeGb}GB），媒体 ${mediaMb}MB`;
        } else {
          usageDesc.textContent = "容量统计";
        }
      }
      if (cleanupStatus) {
        cleanupStatus.textContent = payload.cleanup_enabled ? "已启用" : "未启用";
      }
      if (cleanupDesc) {
        const policy = payload.retention_policy || {};
        const urgent = policy.urgent ?? 180;
        const important = policy.important ?? 90;
        const normal = policy.normal ?? 30;
        cleanupDesc.textContent = `紧急 ${urgent} 天 / 重要 ${important} 天 / 一般 ${normal} 天`;
      }
      if (copyPolicy) {
        const policyMap = {
          urgent_only: "仅紧急",
          key_levels: "重要及以上",
          all: "全量",
          none: "关闭",
        };
        copyPolicy.textContent = policyMap[payload.copy_policy] || payload.copy_policy || "仅紧急";
      }
      if (copyDesc) {
        copyDesc.textContent = "紧急级别双副本";
      }
    };

    applyMetrics(recordings);

    const tbody = document.getElementById("recordings-table-body");
    if (!tbody) return;
    tbody.innerHTML = "";

    const recordingModal = document.getElementById("recording-modal");
    const recordingVideo = document.getElementById("recording-modal-video");
    const recordingDownload = document.getElementById("recording-modal-download");
    const recordingClose = document.getElementById("recording-modal-close");

    const snapshotModal = document.getElementById("snapshot-modal");
    const snapshotImg = document.getElementById("snapshot-modal-img");
    const snapshotDownload = document.getElementById("snapshot-modal-download");
    const snapshotClose = document.getElementById("snapshot-modal-close");

    const openRecordingModal = (url) => {
      if (!recordingModal || !recordingVideo) return;
      const cacheUrl = `${url}${url.includes("?") ? "&" : "?"}t=${Date.now()}`;
      recordingVideo.src = cacheUrl;
      recordingVideo.load();
      recordingVideo.play?.().catch(() => {});
      if (recordingDownload) {
        recordingDownload.href = url;
        recordingDownload.style.display = "inline-flex";
      }
      recordingModal.classList.remove("hidden");
    };

    const closeRecordingModal = () => {
      if (!recordingModal || !recordingVideo) return;
      recordingVideo.pause?.();
      recordingVideo.removeAttribute("src");
      recordingVideo.load();
      if (recordingDownload) {
        recordingDownload.removeAttribute("href");
      }
      recordingModal.classList.add("hidden");
    };

    const openSnapshotModal = (url) => {
      if (!snapshotModal || !snapshotImg) return;
      const cacheUrl = `${url}${url.includes("?") ? "&" : "?"}t=${Date.now()}`;
      snapshotImg.src = cacheUrl;
      if (snapshotDownload) {
        snapshotDownload.href = url;
        snapshotDownload.style.display = "inline-flex";
      }
      snapshotModal.classList.remove("hidden");
    };

    const closeSnapshotModal = () => {
      if (!snapshotModal || !snapshotImg) return;
      snapshotImg.removeAttribute("src");
      if (snapshotDownload) {
        snapshotDownload.removeAttribute("href");
      }
      snapshotModal.classList.add("hidden");
    };

    if (recordingClose && !recordingClose.dataset.bound) {
      recordingClose.dataset.bound = "1";
      recordingClose.addEventListener("click", closeRecordingModal);
    }
    if (recordingModal && !recordingModal.dataset.bound) {
      recordingModal.dataset.bound = "1";
      recordingModal.addEventListener("click", (event) => {
        if (event.target === recordingModal) {
          closeRecordingModal();
        }
      });
    }
    if (snapshotClose && !snapshotClose.dataset.bound) {
      snapshotClose.dataset.bound = "1";
      snapshotClose.addEventListener("click", closeSnapshotModal);
    }
    if (snapshotModal && !snapshotModal.dataset.bound) {
      snapshotModal.dataset.bound = "1";
      snapshotModal.addEventListener("click", (event) => {
        if (event.target === snapshotModal) {
          closeSnapshotModal();
        }
      });
    }

    const recordingDevice = document.getElementById("recording-filter-device");
    const recordingLevel = document.getElementById("recording-filter-level");
    const recordingKey = document.getElementById("recording-filter-key");
    const recordingType = document.getElementById("recording-filter-type");
    const recordingStart = document.getElementById("recording-filter-start");
    const recordingEnd = document.getElementById("recording-filter-end");
    const recordingFilterBtn = document.getElementById("recording-filter-btn");
    const recordingPrev = document.getElementById("recordings-prev");
    const recordingNext = document.getElementById("recordings-next");
    const recordingPageEl = document.getElementById("recordings-page");
    const cleanupBtn = document.getElementById("storage-cleanup-btn");
    const statsChart = document.getElementById("recording-stats-chart");
    const tabVideo = document.getElementById("recording-tab-video");
    const tabSnapshot = document.getElementById("recording-tab-snapshot");
    const pieWrap = document.getElementById("recording-pie");
    const pieVideoCount = document.getElementById("pie-video-count");
    const pieSnapshotCount = document.getElementById("pie-snapshot-count");
    const pieTotal = document.getElementById("pie-total");

    const recordingPageSize = 8;
    let recordingPage = pageState.recordings || 1;
    let recordingTotalPages = 1;

    const deviceInput = document.getElementById("snapshot-filter-device");
    const typeSelect = document.getElementById("snapshot-filter-type");
    const levelSelect = document.getElementById("snapshot-filter-level");
    const startInput = document.getElementById("snapshot-filter-start");
    const endInput = document.getElementById("snapshot-filter-end");
    const filterBtn = document.getElementById("snapshot-filter-btn");
    const snapshotsBody = document.getElementById("snapshots-table-body");
    const selectAllSnap = document.getElementById("snapshots-select-all");
    const deleteSelectedSnap = document.getElementById("snapshots-delete-selected");

    const modal = snapshotModal;
    const modalImg = snapshotImg;
    const modalDownload = snapshotDownload;
    const modalClose = snapshotClose;

    const openModal = (url) => {
      if (!modal || !modalImg) return;
      modalImg.src = url;
      if (modalDownload) {
        modalDownload.href = url;
        modalDownload.style.display = "inline-flex";
      }
      modal.classList.remove("hidden");
    };

    const closeModal = () => {
      if (!modal || !modalImg) return;
      modalImg.removeAttribute("src");
      if (modalDownload) {
        modalDownload.removeAttribute("href");
      }
      modal.classList.add("hidden");
    };

    const buildQuery = () => {
      const params = new URLSearchParams();
      params.set("has_snapshot", "1");
      params.set("page_size", "200");
      if (deviceInput && deviceInput.value.trim()) {
        params.set("device_id", deviceInput.value.trim());
      }
      if (typeSelect && typeSelect.value) {
        params.set("event_type", typeSelect.value);
      }
      if (levelSelect && levelSelect.value) {
        params.set("level", levelSelect.value);
      }
      if (startInput && startInput.value) {
        params.set("start", startInput.value);
      }
      if (endInput && endInput.value) {
        params.set("end", endInput.value);
      }
      return params.toString();
    };

    const buildRecordingQuery = (page, pageSize) => {
      const params = new URLSearchParams();
      params.set("page", String(page || 1));
      params.set("page_size", String(pageSize || recordingPageSize));
      if (recordingDevice && recordingDevice.value.trim()) {
        params.set("device_id", recordingDevice.value.trim());
      }
      if (recordingLevel && recordingLevel.value) {
        params.set("level", recordingLevel.value);
      }
      if (recordingKey && recordingKey.value !== "") {
        params.set("is_key", recordingKey.value);
      }
      if (recordingType && recordingType.value) {
        params.set("file_type", recordingType.value);
      }
      if (recordingStart && recordingStart.value) {
        params.set("start", recordingStart.value);
      }
      if (recordingEnd && recordingEnd.value) {
        params.set("end", recordingEnd.value);
      }
      return params.toString();
    };

    const updateRecordingPager = (total) => {
      recordingTotalPages = Math.max(1, Math.ceil((total || 0) / recordingPageSize));
      if (recordingPage > recordingTotalPages) {
        recordingPage = recordingTotalPages;
      }
      pageState.recordings = recordingPage;
      if (recordingPageEl) {
        recordingPageEl.textContent = `第 ${recordingPage} / ${recordingTotalPages} 页`;
      }
      if (recordingPrev) recordingPrev.disabled = recordingPage <= 1;
      if (recordingNext) recordingNext.disabled = recordingPage >= recordingTotalPages;
    };

    const loadRecordings = async (resetPage = false) => {
      if (resetPage) {
        recordingPage = 1;
      }
      const query = buildRecordingQuery(recordingPage, recordingPageSize);
      let data = await apiFetch(`/api/recordings/?${query}`);
      const total = typeof data.total === "number" ? data.total : (data.items || []).length;
      updateRecordingPager(total);

      if (recordingPage > recordingTotalPages) {
        const retryQuery = buildRecordingQuery(recordingPage, recordingPageSize);
        data = await apiFetch(`/api/recordings/?${retryQuery}`);
      }

      applyMetrics(data);
      const list = data.items || [];
      const tbody = document.getElementById("recordings-table-body");
      if (!tbody) return;
      tbody.innerHTML = "";
      if (!list.length) {
        tbody.innerHTML = '<tr><td colspan="7">暂无数据</td></tr>';
        return;
      }
      list.forEach((item) => {
        const levelLabel = levelLabels[item.level] || item.level;
        const rawPath = item.file_path || "";
        let fileUrl = "";
        if (rawPath.startsWith("http") || rawPath.startsWith("/")) {
          fileUrl = rawPath;
        } else if (rawPath) {
          const lower = rawPath.toLowerCase();
          if (lower.endsWith(".jpg") || lower.endsWith(".jpeg") || lower.endsWith(".png")) {
            fileUrl = `/media/snapshots/${rawPath}`;
          } else {
            const deviceId = item.device__device_id || "";
            if (deviceId) {
              fileUrl = `/media/recordings/${deviceId}/${rawPath}`;
            }
          }
        }
        const fileName = fileUrl ? fileUrl.split("/").pop() : "";
        const isVideo = fileName.toLowerCase().endsWith(".mp4");
        const row = document.createElement("tr");
        row.innerHTML = `
          <td>${item.device__name || "--"}</td>
          <td>${levelLabel}</td>
          <td>${item.is_key ? "是" : "否"}</td>
          <td>${formatTimeLocal(item.start_time_local || item.start_time)}</td>
          <td>${formatTimeLocal(item.end_time_local || item.end_time)}</td>
          <td>${fileUrl ? `<a href="${fileUrl}" target="_blank">${fileName}</a>` : "--"}</td>
          <td>
            ${
              isVideo
                ? `<div class="table-actions">
                    <button class="btn btn-outline js-recording-play" data-url="${fileUrl}">播放</button>
                    <a class="btn btn-outline" href="${fileUrl}" download>下载</a>
                    <button class="btn btn-outline js-recording-delete" data-id="${item.id}">删除</button>
                  </div>`
                : fileUrl
                  ? `<div class="table-actions">
                      <button class="btn btn-outline js-recording-view" data-url="${fileUrl}">查看</button>
                      <a class="btn btn-outline" href="${fileUrl}" download>下载</a>
                      <button class="btn btn-outline js-recording-delete" data-id="${item.id}">删除</button>
                    </div>`
                  : "--"
            }
          </td>
        `;
        tbody.appendChild(row);
      });

      tbody.querySelectorAll(".js-recording-play").forEach((btn) => {
        btn.addEventListener("click", () => {
          const url = btn.dataset.url;
          if (url) openRecordingModal(url);
        });
      });

      tbody.querySelectorAll(".js-recording-view").forEach((btn) => {
        btn.addEventListener("click", () => {
          const url = btn.dataset.url;
          if (url) openSnapshotModal(url);
        });
      });

      tbody.querySelectorAll(".js-recording-delete").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.dataset.id;
          if (!id) return;
          if (!confirm("确定要删除该文件吗？")) return;
          try {
            await requestJson(`/api/recordings/${id}/delete/`, {}, "POST");
            btn.closest("tr")?.remove();
          } catch (err) {
            alert(err?.data?.error || "删除失败，请重试");
          }
        });
      });
    };

    const renderBarSeries = (container, items, field) => {
      if (!container) return;
      if (!items.length) {
        container.innerHTML = "<div class=\"bar-empty\">暂无统计数据</div>";
        return;
      }
      const maxCount = Math.max(...items.map((item) => item[field] || 0), 1);
      container.innerHTML = items
        .map((item) => {
          const value = item[field] || 0;
          const height = Math.round((value / maxCount) * 100);
          return `
            <div class="bar-item">
              <div class="bar-value-top">${value}</div>
              <div class="bar">
                <div class="bar-fill" style="height:${height}%"></div>
              </div>
              <div class="bar-label">${item.date.slice(5)}</div>
            </div>
          `;
        })
        .join("");
    };

    const renderPie = (videoCount, snapshotCount) => {
      if (!pieWrap) return;
      const total = (videoCount || 0) + (snapshotCount || 0);
      const videoPct = total ? Math.round((videoCount / total) * 100) : 0;
      const snapshotPct = total ? 100 - videoPct : 0;
      const pie = pieWrap.querySelector(".pie");
      if (pie) {
        pie.style.background = `conic-gradient(#32d1c7 0deg, #32d1c7 ${videoPct * 3.6}deg, #f5a623 ${videoPct * 3.6}deg, #f5a623 360deg)`;
      }
      if (pieVideoCount) pieVideoCount.textContent = `${videoCount} (${videoPct}%)`;
      if (pieSnapshotCount) pieSnapshotCount.textContent = `${snapshotCount} (${snapshotPct}%)`;
      if (pieTotal) pieTotal.textContent = total;
    };

    const renderRecordingStats = async () => {
      if (!statsChart) return;
      try {
        const stats = await apiFetch("/api/recordings/stats/?days=7");
        const items = stats.items || [];
        const mode = pageState.recordingStatMode || "video";
        renderBarSeries(statsChart, items, mode === "snapshot" ? "snapshot_count" : "video_count");
        renderPie(stats.video_total || 0, stats.snapshot_total || 0);
      } catch (err) {
        statsChart.innerHTML = "<div class=\"bar-empty\">统计加载失败</div>";
      }
    };

    const pageSize = 8;
    let currentPage = pageState.snapshots || 1;
    let snapshotItems = [];
    const pageText = document.getElementById("snapshots-page");
    const prevBtn = document.getElementById("snapshots-prev");
    const nextBtn = document.getElementById("snapshots-next");

    const renderSnapshotPage = () => {
      if (!snapshotsBody) return;
      snapshotsBody.innerHTML = "";
      if (selectAllSnap) selectAllSnap.checked = false;
      const totalPages = Math.max(1, Math.ceil(snapshotItems.length / pageSize));
      if (currentPage > totalPages) currentPage = totalPages;
      pageState.snapshots = currentPage;
      const start = (currentPage - 1) * pageSize;
      const pageItems = snapshotItems.slice(start, start + pageSize);

      if (!pageItems.length) {
        snapshotsBody.innerHTML = '<tr><td colspan="7">暂无数据</td></tr>';
      } else {
        pageItems.forEach((item) => {
          const row = document.createElement("tr");
          const typeLabel = typeLabels[item.event_type] || item.event_type;
          const levelLabel = levelLabels[item.level] || item.level;
          const imgCell = item.snapshot_url
            ? `<img class="snapshot js-snapshot" data-url="${item.snapshot_url}" src="${item.snapshot_url}" alt="截图" />`
            : "--";
          row.innerHTML = `
            <td><input type="checkbox" class="snapshot-row-check" value="${item.id}" /></td>
            <td>${formatTime(item.occurred_at)}</td>
            <td>${item.device__name || item.device__device_id || "--"}</td>
            <td>${typeLabel}</td>
            <td>${levelLabel}</td>
            <td>${imgCell}</td>
            <td><a href="#" class="link snapshot-delete" data-id="${item.id}">删除</a></td>
          `;
          snapshotsBody.appendChild(row);
        });
      }

      if (pageText) pageText.textContent = `第 ${currentPage} / ${totalPages} 页`;
      if (prevBtn) prevBtn.disabled = currentPage <= 1;
      if (nextBtn) nextBtn.disabled = currentPage >= totalPages;
    };

    const loadSnapshots = async (resetPage = false) => {
      if (!snapshotsBody) return;
      const query = buildQuery();
      const events = await apiFetch(`/api/events/?${query}`);
      snapshotItems = events.items || [];
      currentPage = resetPage ? 1 : pageState.snapshots || 1;
      pageState.snapshots = currentPage;
      renderSnapshotPage();
    };

    if (!pageState.recordingStatMode) pageState.recordingStatMode = "video";
    await loadRecordings(false);
    await loadSnapshots(false);
    await renderRecordingStats();

    if (recordingFilterBtn && !recordingFilterBtn.dataset.bound) {
      recordingFilterBtn.dataset.bound = "1";
      recordingFilterBtn.addEventListener("click", () => {
        loadRecordings(true).catch(console.error);
      });
    }

    if (recordingPrev && !recordingPrev.dataset.bound) {
      recordingPrev.dataset.bound = "1";
      recordingPrev.addEventListener("click", () => {
        if (recordingPage > 1) {
          recordingPage -= 1;
          pageState.recordings = recordingPage;
          loadRecordings(false).catch(console.error);
        }
      });
    }

    if (recordingNext && !recordingNext.dataset.bound) {
      recordingNext.dataset.bound = "1";
      recordingNext.addEventListener("click", () => {
        if (recordingPage < recordingTotalPages) {
          recordingPage += 1;
          pageState.recordings = recordingPage;
          loadRecordings(false).catch(console.error);
        }
      });
    }

    if (tabVideo && !tabVideo.dataset.bound) {
      tabVideo.dataset.bound = "1";
      tabVideo.addEventListener("click", () => {
        pageState.recordingStatMode = "video";
        tabVideo.classList.add("active");
        tabSnapshot?.classList.remove("active");
        renderRecordingStats().catch(console.error);
      });
    }
    if (tabSnapshot && !tabSnapshot.dataset.bound) {
      tabSnapshot.dataset.bound = "1";
      tabSnapshot.addEventListener("click", () => {
        pageState.recordingStatMode = "snapshot";
        tabSnapshot.classList.add("active");
        tabVideo?.classList.remove("active");
        renderRecordingStats().catch(console.error);
      });
    }

    if (cleanupBtn && !cleanupBtn.dataset.bound) {
      cleanupBtn.dataset.bound = "1";
      cleanupBtn.addEventListener("click", async () => {
        if (!window.confirm("确认执行一次清理任务吗？")) return;
        const originalText = cleanupBtn.textContent;
        cleanupBtn.disabled = true;
        cleanupBtn.textContent = "清理中...";
        try {
          const result = await postJson("/api/storage/cleanup/");
          const removed = (result.removed_expired || 0) + (result.removed_missing_recordings || 0);
          const snapshots = result.removed_missing_snapshots || 0;
          const repaired = result.repaired_copies || 0;
          alert(`清理完成：录制 ${removed} 条，截图 ${snapshots} 条，副本修复 ${repaired} 条`);
          await loadRecordings(false);
          await loadSnapshots(false);
          await renderRecordingStats();
        } catch (err) {
          alert(err?.data?.error || "清理失败，请重试");
        } finally {
          cleanupBtn.disabled = false;
          cleanupBtn.textContent = originalText;
        }
      });
    }

    if (filterBtn && !filterBtn.dataset.bound) {
      filterBtn.dataset.bound = "1";
      filterBtn.onclick = () => {
        loadSnapshots(true).catch(console.error);
      };
    }

    if (snapshotsBody && !snapshotsBody.dataset.bound) {
      snapshotsBody.dataset.bound = "1";
      snapshotsBody.addEventListener("click", (event) => {
        const img = event.target.closest(".js-snapshot");
        if (!img) return;
        event.preventDefault();
        const url = img.dataset.url;
        if (url) {
          openModal(url);
        }
      });
    }

    if (snapshotsBody && !snapshotsBody.dataset.deleteBound) {
      snapshotsBody.dataset.deleteBound = "1";
      snapshotsBody.addEventListener("click", (event) => {
        const del = event.target.closest(".snapshot-delete");
        if (!del) return;
        event.preventDefault();
        const id = del.dataset.id;
        if (id && window.confirm("确认删除该截图记录吗？")) {
          postJson("/api/events/batch/", { action: "delete", ids: [id] })
            .then(() => loadSnapshots(false))
            .catch(console.error);
        }
      });
    }

    if (prevBtn && !prevBtn.dataset.bound) {
      prevBtn.dataset.bound = "1";
      prevBtn.addEventListener("click", () => {
        if (currentPage > 1) {
          currentPage -= 1;
          pageState.snapshots = currentPage;
          renderSnapshotPage();
        }
      });
    }

    if (nextBtn && !nextBtn.dataset.bound) {
      nextBtn.dataset.bound = "1";
      nextBtn.addEventListener("click", () => {
        currentPage += 1;
        pageState.snapshots = currentPage;
        renderSnapshotPage();
      });
    }

    if (selectAllSnap && !selectAllSnap.dataset.bound) {
      selectAllSnap.dataset.bound = "1";
      selectAllSnap.addEventListener("change", () => {
        const checks = snapshotsBody.querySelectorAll(".snapshot-row-check");
        checks.forEach((el) => {
          el.checked = selectAllSnap.checked;
        });
      });
    }

    if (deleteSelectedSnap && !deleteSelectedSnap.dataset.bound) {
      deleteSelectedSnap.dataset.bound = "1";
      deleteSelectedSnap.addEventListener("click", () => {
        const selected = Array.from(
          snapshotsBody.querySelectorAll(".snapshot-row-check:checked")
        ).map((el) => el.value);
        if (!selected.length) {
          alert("请先选择要删除的截图记录");
          return;
        }
        if (!window.confirm(`确认删除选中的 ${selected.length} 条截图记录吗？`)) return;
        postJson("/api/events/batch/", { action: "delete", ids: selected })
          .then(() => loadSnapshots(false))
          .catch(console.error);
      });
    }
  };

  const renderDrone = async () => {
    const mapEl = document.getElementById("drone-map");
    if (!mapEl) return;

    if (droneTelemetryTimer) {
      clearInterval(droneTelemetryTimer);
      droneTelemetryTimer = null;
    }
    if (droneAlertsTimer) {
      clearInterval(droneAlertsTimer);
      droneAlertsTimer = null;
    }
    if (dronePlaybackTimer) {
      clearInterval(dronePlaybackTimer);
      dronePlaybackTimer = null;
    }
    if (droneStreamStatsTimer) {
      clearInterval(droneStreamStatsTimer);
      droneStreamStatsTimer = null;
    }
    if (droneVideoAiTimer) {
      clearInterval(droneVideoAiTimer);
      droneVideoAiTimer = null;
    }
    if (droneVideoAiRefreshTimer) {
      clearTimeout(droneVideoAiRefreshTimer);
      droneVideoAiRefreshTimer = null;
    }
    if (droneLiveEventSource) {
      try {
        droneLiveEventSource.close();
      } catch (error) {
        console.warn("close drone live event source failed", error);
      }
      droneLiveEventSource = null;
    }
    if (droneLiveSocket) {
      try {
        droneLiveSocket._manualClose = true;
        droneLiveSocket.close();
      } catch (error) {
        console.warn("close drone live socket failed", error);
      }
      droneLiveSocket = null;
    }

    if (mapEl._droneMap && typeof mapEl._droneMap.destroy === "function") {
      try {
        mapEl._droneMap.destroy();
      } catch (error) {
        console.warn("destroy drone map failed", error);
      }
      mapEl._droneMap = null;
    }

    const deviceSelectEl = document.getElementById("drone-device-select");
    const refreshBtn = document.getElementById("drone-refresh-btn");
    const simulateBtn = document.getElementById("drone-simulate-btn");
    const sceneSelectEl = document.getElementById("drone-scene-select");
    const sceneApplyBtn = document.getElementById("drone-scene-apply-btn");
    const addBtn = document.getElementById("drone-manage-add-btn");
    const editBtn = document.getElementById("drone-manage-edit-btn");
    const deleteBtn = document.getElementById("drone-manage-delete-btn");

    const statusEl = document.getElementById("drone-status");
    const batteryEl = document.getElementById("drone-battery");
    const pilotEl = document.getElementById("drone-pilot");
    const lastSeenEl = document.getElementById("drone-last-seen");
    const telemetryListEl = document.getElementById("drone-telemetry-list");
    const alertListEl = document.getElementById("drone-alert-list");
    const alertRadiusEl = document.getElementById("drone-alert-radius");
    const alertRefreshIntervalEl = document.getElementById("drone-alert-refresh-interval");
    const alertRefreshStatusEl = document.getElementById("drone-alert-refresh-status");
    const alertGroupByEl = document.getElementById("drone-alert-group-by");
    const alertSelectAllEl = document.getElementById("drone-alert-select-all");
    const alertSelectedCountEl = document.getElementById("drone-alert-selected-count");
    const alertBatchConfirmBtn = document.getElementById("drone-alert-batch-confirm");
    const alertBatchFalseBtn = document.getElementById("drone-alert-batch-false");
    const alertBatchDeleteBtn = document.getElementById("drone-alert-batch-delete");
    const alertMinConfEl = document.getElementById("drone-alert-min-conf");
    const alertMinHitsEl = document.getElementById("drone-alert-min-hits");
    const alertHitWindowEl = document.getElementById("drone-alert-hit-window");
    const alertCooldownEl = document.getElementById("drone-alert-cooldown");
    const alertConfigSaveBtn = document.getElementById("drone-alert-config-save");
    const alertConfigResetBtn = document.getElementById("drone-alert-config-reset");
    const alertConfigTipEl = document.getElementById("drone-alert-config-tip");
    const alertRefreshBtn = document.getElementById("drone-alert-refresh-btn");
    const alertAutoFocusEl = document.getElementById("drone-alert-autofocus");
    const alertBannerEl = document.getElementById("drone-alert-live-banner");

    const playbackToggleBtn = document.getElementById("drone-playback-toggle");
    const playbackLiveBtn = document.getElementById("drone-playback-live");
    const playbackSpeedEl = document.getElementById("drone-playback-speed");
    const playbackSlider = document.getElementById("drone-playback-slider");
    const playbackStartEl = document.getElementById("drone-playback-start");
    const playbackEndEl = document.getElementById("drone-playback-end");
    const playbackCurrentEl = document.getElementById("drone-playback-current");

    const player = document.getElementById("drone-player");
    const mjpeg = document.getElementById("drone-mjpeg");
    const tip = document.getElementById("drone-player-tip");
    const playerTitle = document.getElementById("drone-player-title");
    const streamMetaEl = document.getElementById("drone-stream-meta");
    const streamModeEl = document.getElementById("drone-stream-mode");
    const streamStateEl = document.getElementById("drone-stream-state");
    const streamAiEl = document.getElementById("drone-stream-ai");
    const streamAiDebugEl = document.getElementById("drone-stream-ai-debug");
    const streamResolutionEl = document.getElementById("drone-stream-resolution");
    const streamBufferEl = document.getElementById("drone-stream-buffer");
    const streamLatencyEl = document.getElementById("drone-stream-latency");
    const streamFpsEl = document.getElementById("drone-stream-fps");
    const streamDroppedEl = document.getElementById("drone-stream-dropped");
    const mapTipEl = document.getElementById("drone-map-tip");
    const waypointToggleBtn = document.getElementById("drone-waypoint-toggle");
    const waypointClearBtn = document.getElementById("drone-waypoint-clear");
    const waypointSaveBtn = document.getElementById("drone-waypoint-save");
    const rtlBtn = document.getElementById("drone-rtl-btn");
    const noFlyToggleBtn = document.getElementById("drone-nofly-toggle");
    const noFlyFinishBtn = document.getElementById("drone-nofly-finish");
    const noFlyClearBtn = document.getElementById("drone-nofly-clear");
    const noFlySaveBtn = document.getElementById("drone-nofly-save");
    const consoleMetaEl = document.getElementById("drone-console-meta");
    const commandBarEl = document.getElementById("drone-command-bar");
    const commandTextEl = document.getElementById("drone-command-text");
    const commandMetaEl = document.getElementById("drone-command-meta");
    const commandRetryBtn = document.getElementById("drone-command-retry-btn");
    const commandHistoryListEl = document.getElementById("drone-command-history-list");
    const commandHistoryStatusFilterEl = document.getElementById("drone-command-history-status");
    const commandHistoryTypeFilterEl = document.getElementById("drone-command-history-type");
    const commandHistoryExportBtn = document.getElementById("drone-command-history-export-btn");

    const modalEl = document.getElementById("drone-modal");
    const modalTitleEl = document.getElementById("drone-modal-title");
    const modalCloseBtn = document.getElementById("drone-modal-close");
    const formEl = document.getElementById("drone-form");
    const formErrorEl = document.getElementById("drone-form-error");
    const formSubmitBtn = document.getElementById("drone-form-submit");
    const formCancelBtn = document.getElementById("drone-form-cancel");

    const fieldInternalId = document.getElementById("drone-internal-id");
    const fieldDroneId = document.getElementById("drone-device-id");
    const fieldName = document.getElementById("drone-name");
    const fieldStatus = document.getElementById("drone-status-field");
    const fieldRegion = document.getElementById("drone-region-field");
    const fieldPilot = document.getElementById("drone-pilot-field");
    const fieldStream = document.getElementById("drone-stream-field");
    const fieldHomeLng = document.getElementById("drone-home-lng-field");
    const fieldHomeLat = document.getElementById("drone-home-lat-field");
    const fieldBattery = document.getElementById("drone-battery-field");

    const renderMapNotice = (title, detail) => {
      mapEl.innerHTML = `
        <div class="map-empty-state">
          <div class="map-empty-title">${escapeHtml(title)}</div>
          <div class="map-empty-desc">${escapeHtml(detail)}</div>
        </div>
      `;
    };

    const amapKey = (mapEl.dataset.amapKey || "").trim();
    const amapSecurityJsCode = (mapEl.dataset.amapSecurityJsCode || "").trim();
    const forceFallback = String(mapEl.dataset.forceFallback || "").trim() === "1";
    if (!amapKey || amapKey === "YOUR_AMAP_KEY") {
      renderMapNotice("无人机地图未启用", "未检测到有效 AMap Key（AMAP_KEY）");
      return;
    }
    if (forceFallback) {
      renderMapNotice("无人机地图未启用", "当前配置为强制备用底图模式，请关闭 MAP_FORCE_FALLBACK");
      return;
    }
    let amapReady = false;
    try {
      amapReady = await ensureAmapRuntime({
        amapKey,
        amapSecurityJsCode,
      });
    } catch (error) {
      console.error(error);
      amapReady = false;
    }
    let usingLeafletShim = false;
    if (!amapReady) {
      const leafletReady = await ensureLeafletRuntime();
      if (!leafletReady) {
        const currentHost = String(window.location.host || "").trim() || "unknown-host";
        renderMapNotice(
          "无人机地图加载失败",
          `高德地图脚本加载失败（当前域名：${currentHost}），且高德兼容底图不可用`
        );
        return;
      }
      const shim = createLeafletAmapShim();
      if (!shim) {
        renderMapNotice("无人机地图加载失败", "高德兼容底图初始化失败");
        return;
      }
      window.AMap = shim;
      usingLeafletShim = true;
      if (mapTipEl) {
        mapTipEl.textContent = "无人机地图：高德 JS API 不可用，已切换高德兼容底图";
      }
    }

    const toNumber = (value) => {
      if (value === null || value === undefined || value === "") return null;
      const num = Number(value);
      return Number.isFinite(num) ? num : null;
    };
    const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
    const statusTextMap = {
      online: "在线",
      offline: "离线",
      fault: "故障",
    };
    const commandStatusTextMap = {
      dispatched: "已下发",
      running: "执行中",
      success: "已完成",
      failed: "失败",
    };
    const scenarioLabelMap = {
      fire: "火情",
      intrusion: "入侵",
      traffic: "交通",
    };

    let map = null;
    try {
      map = new window.AMap.Map(mapEl, {
        zoom: 13,
        center: [116.397428, 39.90923],
        viewMode: "2D",
        resizeEnable: true,
      });
    } catch (error) {
      console.error(error);
      renderMapNotice("无人机地图加载失败", "高德地图初始化失败，请检查 Key 与安全密钥配置");
      return;
    }
    mapEl._droneMap = map;
    const droneMapDomReady = usingLeafletShim ? true : await waitForAmapDomReady(mapEl);
    if (!droneMapDomReady) {
      try {
        if (map && typeof map.destroy === "function") {
          map.destroy();
        }
      } catch (destroyError) {
        console.warn(destroyError);
      }
      const leafletReady = await ensureLeafletRuntime();
      if (!leafletReady) {
        mapEl._droneMap = null;
        const currentHost = String(window.location.host || "").trim() || "unknown-host";
        renderMapNotice(
          "无人机地图加载失败",
          `高德底图未返回（当前域名：${currentHost}），且高德兼容底图不可用`
        );
        return;
      }
      const shim = createLeafletAmapShim();
      if (!shim) {
        mapEl._droneMap = null;
        renderMapNotice("无人机地图加载失败", "高德兼容底图初始化失败");
        return;
      }
      window.AMap = shim;
      usingLeafletShim = true;
      map = new window.AMap.Map(mapEl, {
        zoom: 13,
        center: [116.397428, 39.90923],
        viewMode: "2D",
        resizeEnable: true,
      });
      mapEl._droneMap = map;
      if (mapTipEl) {
        mapTipEl.textContent = "无人机地图：高德底图不可用，已切换高德兼容底图";
      }
    }
    const marker = new window.AMap.Marker({
      map,
      offset: new window.AMap.Pixel(-12, -30),
      zIndex: 130,
    });
    const trail = new window.AMap.Polyline({
      map,
      strokeColor: "#14b8a6",
      strokeWeight: 5,
      strokeOpacity: 0.9,
      strokeStyle: "solid",
      lineJoin: "round",
      lineCap: "round",
      zIndex: 120,
    });
    const missionLine = new window.AMap.Polyline({
      map,
      strokeColor: "#2563eb",
      strokeWeight: 3,
      strokeOpacity: 0.95,
      strokeStyle: "dashed",
      lineJoin: "round",
      lineCap: "round",
      zIndex: 115,
    });
    const noFlyDraftLine = new window.AMap.Polyline({
      map,
      strokeColor: "#ef4444",
      strokeWeight: 2,
      strokeOpacity: 0.9,
      strokeStyle: "dashed",
      lineJoin: "round",
      lineCap: "round",
      zIndex: 160,
    });

    let regionItems = [];
    let droneItems = [];
    let selectedDrone = null;
    let telemetryRows = [];
    let hasCentered = false;
    let playbackMode = false;
    let playbackRunning = false;
    let playbackIndex = 0;
    let playbackSpeed = 1;
    let markerAnimTimer = null;
    let alertMarkers = [];
    let alertLookup = new Map();
    let activeAlertEventId = null;
    let activeAlertCircle = null;
    let liveMessageCount = 0;
    let alertHeadEventId = null;
    let alertBannerTimer = null;
    let alertFetching = false;
    let alertLastRefreshAt = "";
    let alertKnownIds = new Set();
    let alertRefreshMs = Number(localStorage.getItem("droneAlertRefreshMs") || "5000");
    let alertGroupBy = String(localStorage.getItem("droneAlertGroupBy") || "type").toLowerCase();
    let alertSelectedIds = new Set();
    let alertVisibleIds = [];
    let alertGroupCollapsed = {};
    let latestAlertItems = [];
    let latestAlertNewIds = new Set();
    let droneAlertConfig = null;
    let droneAlertDefaults = null;
    let canSaveDroneAlertConfig = false;
    let autoFocusNewAlert = localStorage.getItem("droneAlertAutoFocus") !== "0";
    let streamQualitySnapshot = null;
    let missionWaypoints = [];
    let noFlyZones = [];
    let noFlyDraftPoints = [];
    let isWaypointMode = false;
    let isNoFlyMode = false;
    let missionMarkers = [];
    let noFlyPolygons = [];
    let commandStateCache = null;
    let commandHistoryCache = [];
    let commandHistoryFilterStatus = "";
    let commandHistoryFilterType = "";
    let videoAiIngesting = false;
    let videoAiLastIngestAt = 0;
    let videoAiLastAlertPullAt = 0;
    let videoAiCrossOriginBlocked = false;
    let videoAiLastStreamUrl = "";
    let videoAiLastDetectText = "待机";
    const videoAiCanvas = document.createElement("canvas");
    videoAiCanvas.width = 224;
    videoAiCanvas.height = 126;
    const videoAiCtx = videoAiCanvas.getContext("2d", { willReadFrequently: true });

    if (alertAutoFocusEl) {
      alertAutoFocusEl.checked = autoFocusNewAlert;
      alertAutoFocusEl.onchange = () => {
        autoFocusNewAlert = !!alertAutoFocusEl.checked;
        localStorage.setItem("droneAlertAutoFocus", autoFocusNewAlert ? "1" : "0");
      };
    }
    const alertGroupChoices = new Set(["none", "type", "level"]);
    if (!alertGroupChoices.has(alertGroupBy)) {
      alertGroupBy = "type";
    }
    if (alertGroupByEl) {
      alertGroupByEl.value = alertGroupBy;
      alertGroupByEl.onchange = () => {
        const next = String(alertGroupByEl.value || "type").toLowerCase();
        alertGroupBy = alertGroupChoices.has(next) ? next : "type";
        localStorage.setItem("droneAlertGroupBy", alertGroupBy);
        rerenderAlerts();
      };
    }
    const historyStatusCandidates = new Set(["", "dispatched", "running", "success", "failed"]);
    const cachedHistoryStatus = String(localStorage.getItem("droneHistoryFilterStatus") || "").toLowerCase();
    const cachedHistoryType = String(localStorage.getItem("droneHistoryFilterType") || "").toLowerCase();
    commandHistoryFilterStatus = historyStatusCandidates.has(cachedHistoryStatus) ? cachedHistoryStatus : "";
    commandHistoryFilterType = cachedHistoryType;
    if (commandHistoryStatusFilterEl) {
      commandHistoryStatusFilterEl.value = commandHistoryFilterStatus;
      commandHistoryStatusFilterEl.onchange = () => {
        const next = String(commandHistoryStatusFilterEl.value || "").toLowerCase();
        commandHistoryFilterStatus = historyStatusCandidates.has(next) ? next : "";
        localStorage.setItem("droneHistoryFilterStatus", commandHistoryFilterStatus);
        renderCommandHistory(commandHistoryCache);
      };
    }
    if (commandHistoryTypeFilterEl) {
      commandHistoryTypeFilterEl.onchange = () => {
        commandHistoryFilterType = String(commandHistoryTypeFilterEl.value || "").toLowerCase();
        localStorage.setItem("droneHistoryFilterType", commandHistoryFilterType);
        renderCommandHistory(commandHistoryCache);
      };
    }
    if (commandHistoryExportBtn) {
      commandHistoryExportBtn.onclick = () => {
        exportCommandHistoryCsv(filteredCommandHistoryRows());
      };
    }
    if (alertBannerEl && !alertBannerEl.dataset.bound) {
      alertBannerEl.dataset.bound = "1";
      alertBannerEl.addEventListener("click", () => {
        if (alertHeadEventId) {
          highlightAlertOnMap(alertHeadEventId);
        }
        hideAlertBanner();
      });
    }

    const streamReadyStateMap = {
      0: "未就绪",
      1: "已获取元数据",
      2: "已有当前帧",
      3: "可播放",
      4: "可流畅播放",
    };

    const streamNetworkStateMap = {
      0: "网络空闲",
      1: "网络请求中",
      2: "网络已加载",
      3: "无可用源",
    };

    const setStreamStat = (el, value) => {
      if (!el) return;
      el.textContent = value === null || value === undefined || value === "" ? "--" : String(value);
    };

    const resetStreamStatsPanel = () => {
      setStreamStat(streamModeEl, "--");
      setStreamStat(streamStateEl, "--");
      setStreamStat(streamAiEl, "待机");
      setStreamStat(streamAiDebugEl, "AI调试：--");
      setStreamStat(streamResolutionEl, "--");
      setStreamStat(streamBufferEl, "--");
      setStreamStat(streamLatencyEl, "--");
      setStreamStat(streamFpsEl, "--");
      setStreamStat(streamDroppedEl, "--");
    };

    const streamModeText = (streamUrl) => {
      const lower = String(streamUrl || "").toLowerCase();
      if (!lower) return "--";
      if (isMjpeg(lower)) return "MJPEG";
      const record = players.get(player);
      if (record?.type === "hls") return "HLS.js";
      if (record?.type === "flv") return "FLV.js";
      if (lower.includes(".m3u8")) return "HLS(原生)";
      if (lower.includes(".flv")) return "FLV";
      return "HTTP视频";
    };

    const getBufferedAheadSec = () => {
      if (!player || !player.buffered || !player.buffered.length) return null;
      const current = Number(player.currentTime || 0);
      for (let i = 0; i < player.buffered.length; i += 1) {
        const start = player.buffered.start(i);
        const end = player.buffered.end(i);
        if (current >= start && current <= end) {
          return Math.max(0, end - current);
        }
      }
      const end = player.buffered.end(player.buffered.length - 1);
      return Number.isFinite(end) ? Math.max(0, end - current) : null;
    };

    const getLiveLatencySec = (streamUrl) => {
      const record = players.get(player);
      if (record?.type === "hls" && Number.isFinite(record.instance?.latency)) {
        return Math.max(0, Number(record.instance.latency));
      }
      const lower = String(streamUrl || "").toLowerCase();
      if (!lower.includes(".m3u8") && !lower.includes(".flv")) return null;
      if (!player || !player.seekable || !player.seekable.length) return null;
      const liveEdge = player.seekable.end(player.seekable.length - 1);
      const current = Number(player.currentTime || 0);
      if (!Number.isFinite(liveEdge) || !Number.isFinite(current)) return null;
      return Math.max(0, liveEdge - current);
    };

    const updateStreamStats = () => {
      const streamUrl = sanitizeStreamUrl(selectedDrone?.stream_url || "");
      if (!selectedDrone || !streamUrl) {
        streamQualitySnapshot = null;
        resetStreamStatsPanel();
        return;
      }

      setStreamStat(streamModeEl, streamModeText(streamUrl));

      if (isMjpeg(streamUrl)) {
        const online = !!(mjpeg && mjpeg.complete && mjpeg.naturalWidth > 0);
        setStreamStat(streamStateEl, online ? "在线(MJPEG)" : "连接中");
        setStreamStat(
          streamResolutionEl,
          mjpeg && mjpeg.naturalWidth && mjpeg.naturalHeight
            ? `${mjpeg.naturalWidth}x${mjpeg.naturalHeight}`
            : "--"
        );
        setStreamStat(streamBufferEl, "N/A");
        setStreamStat(streamLatencyEl, "N/A");
        setStreamStat(streamFpsEl, "N/A");
        setStreamStat(streamDroppedEl, "N/A");
        streamQualitySnapshot = null;
        return;
      }

      const ready = Number(player?.readyState ?? 0);
      const network = Number(player?.networkState ?? 0);
      const stateParts = [];
      stateParts.push(streamReadyStateMap[ready] || `ready:${ready}`);
      if (network in streamNetworkStateMap) {
        stateParts.push(streamNetworkStateMap[network]);
      }
      if (player?.paused) {
        stateParts.push("暂停");
      } else if (ready >= 3) {
        stateParts.push("播放中");
      }
      if (player?.error) {
        stateParts.push("异常");
      }
      setStreamStat(streamStateEl, stateParts.join(" · "));
      setStreamStat(
        streamResolutionEl,
        player && player.videoWidth && player.videoHeight ? `${player.videoWidth}x${player.videoHeight}` : "--"
      );

      const buffered = getBufferedAheadSec();
      setStreamStat(streamBufferEl, buffered === null ? "--" : `${buffered.toFixed(1)}s`);

      const latency = getLiveLatencySec(streamUrl);
      setStreamStat(streamLatencyEl, latency === null ? "--" : `${latency.toFixed(1)}s`);

      let fpsText = "--";
      let dropText = "--";
      if (player && typeof player.getVideoPlaybackQuality === "function") {
        const q = player.getVideoPlaybackQuality();
        if (q && Number.isFinite(q.totalVideoFrames) && Number.isFinite(q.droppedVideoFrames)) {
          const now = performance.now();
          if (streamQualitySnapshot) {
            const dt = (now - streamQualitySnapshot.t) / 1000;
            const deltaTotal = q.totalVideoFrames - streamQualitySnapshot.total;
            const deltaDropped = q.droppedVideoFrames - streamQualitySnapshot.dropped;
            if (dt > 0.2 && deltaTotal >= 0) {
              const fps = deltaTotal / dt;
              fpsText = Number.isFinite(fps) ? `${fps.toFixed(1)} fps` : "--";
              const ratio = deltaTotal > 0 ? (Math.max(0, deltaDropped) / deltaTotal) * 100 : 0;
              dropText = `${Math.max(0, ratio).toFixed(1)}%`;
            }
          }
          streamQualitySnapshot = {
            t: now,
            total: q.totalVideoFrames,
            dropped: q.droppedVideoFrames,
          };
        }
      } else {
        streamQualitySnapshot = null;
      }
      setStreamStat(streamFpsEl, fpsText);
      setStreamStat(streamDroppedEl, dropText);
    };

    const setVideoAiStatus = (text) => {
      videoAiLastDetectText = String(text || "待机");
      setStreamStat(streamAiEl, videoAiLastDetectText);
    };

    const formatVideoAiDebug = (signal) => {
      if (!signal) return "AI调试：--";
      const warmPct = `${(Number(signal.warmRatio || 0) * 100).toFixed(3)}%`;
      const hotPct = `${(Number(signal.hotRatio || 0) * 100).toFixed(3)}%`;
      const brightPct = `${(Number(signal.brightRatio || 0) * 100).toFixed(2)}%`;
      const confPct = `${(Number(signal.confidence || 0) * 100).toFixed(1)}%`;
      const minConfPct = `${(Number(signal.minConf || 0) * 100).toFixed(1)}%`;
      const reason = String(signal.reason || "").trim();
      return `AI调试：warm ${warmPct} · hot ${hotPct} · bright ${brightPct} · conf ${confPct}(阈值${minConfPct})${
        reason ? ` · 原因:${reason}` : ""
      }`;
    };

    const setVideoAiDebug = (text) => {
      setStreamStat(streamAiDebugEl, String(text || "AI调试：--"));
    };

    const resolveDroneIngestPoint = () => {
      const latest = telemetryRows.length ? telemetryRows[telemetryRows.length - 1] : null;
      const lat =
        toNumber(latest?.latitude) ??
        toNumber(selectedDrone?.latitude) ??
        toNumber(selectedDrone?.home_latitude);
      const lng =
        toNumber(latest?.longitude) ??
        toNumber(selectedDrone?.longitude) ??
        toNumber(selectedDrone?.home_longitude);
      if (lat === null || lng === null) return null;
      return { latitude: lat, longitude: lng };
    };

    const inspectVideoFireSignal = () => {
      if (!videoAiCtx || !player || player.readyState < 2 || !player.videoWidth || !player.videoHeight) {
        return null;
      }
      const width = videoAiCanvas.width;
      const height = videoAiCanvas.height;
      videoAiCtx.drawImage(player, 0, 0, width, height);
      const frame = videoAiCtx.getImageData(0, 0, width, height);
      const data = frame.data || [];
      if (!data.length) return null;

      let warmCount = 0;
      let hotCount = 0;
      let brightCount = 0;
      let total = 0;
      for (let i = 0; i < data.length; i += 4) {
        const r = data[i];
        const g = data[i + 1];
        const b = data[i + 2];
        total += 1;
        const maxc = Math.max(r, g, b);
        const isBright = maxc >= 145;
        if (isBright) brightCount += 1;
        const isWarm =
          r >= 145 &&
          g >= 60 &&
          b <= 150 &&
          r > g &&
          g >= b * 0.75 &&
          (r - b) >= 35 &&
          isBright;
        if (isWarm) warmCount += 1;
        const isHot = r >= 215 && g >= 95 && b <= 130 && (r - g) >= 35;
        if (isHot) hotCount += 1;
      }
      if (!total) return null;
      const warmRatio = warmCount / total;
      const hotRatio = hotCount / total;
      const brightRatio = brightCount / total;
      const fireStrength = warmRatio * 10 + hotRatio * 18 + brightRatio * 1.5;
      const confidence = clamp(0.2 + fireStrength, 0.01, 0.99);
      const warmMin = 0.003;
      const hotMin = 0.0002;
      const minConf = clamp(
        Number(alertMinConfEl?.value || droneAlertConfig?.min_conf || 0.35),
        0.01,
        0.99
      );
      const hitWarm = warmRatio >= warmMin;
      const hitHot = hotRatio >= hotMin;
      const hitConf = confidence >= minConf;
      const hit = hitWarm && hitHot && hitConf;
      let reason = "";
      if (!hitWarm) reason = `warm<${(warmMin * 100).toFixed(2)}%`;
      else if (!hitHot) reason = `hot<${(hotMin * 100).toFixed(2)}%`;
      else if (!hitConf) reason = `conf<${(minConf * 100).toFixed(1)}%`;
      return { hit, confidence, warmRatio, hotRatio, brightRatio, minConf, reason };
    };

    const captureVideoSnapshotBase64 = () => {
      if (!videoAiCanvas || !videoAiCtx || !player || player.readyState < 2 || !player.videoWidth || !player.videoHeight) {
        return "";
      }
      try {
        videoAiCtx.drawImage(player, 0, 0, videoAiCanvas.width, videoAiCanvas.height);
        return videoAiCanvas.toDataURL("image/jpeg", 0.82) || "";
      } catch (error) {
        const msg = String(error?.message || error || "");
        if (msg.toLowerCase().includes("tainted") || msg.includes("cross-origin")) {
          videoAiCrossOriginBlocked = true;
        }
        return "";
      }
    };

    const sendVideoAiDetection = async (signal) => {
      if (!selectedDrone?.drone_id || !signal?.hit) return;
      const point = resolveDroneIngestPoint();
      if (!point) {
        setVideoAiStatus("无定位");
        setVideoAiDebug(`${formatVideoAiDebug(signal)} · 上报失败: 无定位`);
        return;
      }
      const nowMs = Date.now();
      if (videoAiIngesting || nowMs - videoAiLastIngestAt < 2800) return;
      videoAiIngesting = true;
      try {
        const payload = {
          drone_id: selectedDrone.drone_id,
          latitude: point.latitude,
          longitude: point.longitude,
          source: "video_ai",
          captured_at: new Date().toISOString(),
          snapshot_base64: captureVideoSnapshotBase64(),
          detections: [
            {
              event_type: "fire",
              label: "video_fire",
              object_label: "video_fire",
              confidence: Number(signal.confidence.toFixed(3)),
              track_id: "video-fire-track",
            },
          ],
          extra: {
            video_ai: {
              warm_ratio: Number(signal.warmRatio.toFixed(6)),
              hot_ratio: Number(signal.hotRatio.toFixed(6)),
              bright_ratio: Number(signal.brightRatio.toFixed(6)),
            },
          },
        };
        const resp = await postJson("/api/drone/telemetry/ingest/", payload);
        videoAiLastIngestAt = nowMs;
        const created = Number(resp?.auto_alerts_created || 0);
        const summary = resp?.auto_alert_summary && typeof resp.auto_alert_summary === "object"
          ? resp.auto_alert_summary
          : {};
        const blockedConf = Number(summary?.blocked_conf || 0);
        const blockedHits = Number(summary?.blocked_hits || 0);
        const blockedCooldown = Number(summary?.blocked_cooldown || 0);
        const blockedCapacity = Number(summary?.blocked_capacity || 0);
        const minHits = Number(summary?.min_hits || 0);
        const maxHits = Number(summary?.max_hits_seen || 0);
        const nextEmit = Number(summary?.next_emit_in_seconds || 0);
        let reasonText = "";
        if (created > 0) {
          reasonText = "触发成功";
        } else if (blockedCooldown > 0) {
          const remain = Math.max(0, Math.ceil(nextEmit));
          reasonText = `冷却中 ${remain}s`;
          setVideoAiStatus(`冷却中 ${remain}s`);
        } else if (blockedHits > 0) {
          reasonText = `连击不足 ${maxHits}/${Math.max(1, minHits)}`;
          setVideoAiStatus(`累计中 ${maxHits}/${Math.max(1, minHits)}`);
        } else if (blockedConf > 0) {
          reasonText = "置信度不足";
        } else if (blockedCapacity > 0) {
          reasonText = "单次上报已达上限";
        }
        setVideoAiDebug(
          `${formatVideoAiDebug(signal)} · 上报成功 · 新增告警 ${created} · 候选 ${Number(
            resp?.auto_alert_detections || 0
          )}${reasonText ? ` · ${reasonText}` : ""}`
        );
        // Keep alert panel fresh even during cooldown cycles.
        const nowPull = Date.now();
        if (!document.hidden && nowPull - videoAiLastAlertPullAt >= 1500) {
          videoAiLastAlertPullAt = nowPull;
          fetchLinkedAlerts({ source: created > 0 ? "video-ai-created" : "video-ai-sync" }).catch(console.error);
        }
        if (blockedCooldown > 0 && nextEmit > 0) {
          if (droneVideoAiRefreshTimer) {
            clearTimeout(droneVideoAiRefreshTimer);
            droneVideoAiRefreshTimer = null;
          }
          const delayMs = Math.max(600, Math.min(15000, Math.ceil(nextEmit * 1000) + 400));
          droneVideoAiRefreshTimer = setTimeout(() => {
            droneVideoAiRefreshTimer = null;
            if (document.hidden || !selectedDrone?.drone_id) return;
            videoAiLastAlertPullAt = Date.now();
            fetchLinkedAlerts({ source: "video-ai-cooldown-edge" }).catch(console.error);
          }, delayMs);
        }
        if (created > 0) {
          showAlertBanner(`视频AI触发火情告警：新增 ${created} 条`, 3);
        }
      } catch (error) {
        const message = String(error?.data?.error || error?.message || "");
        setVideoAiStatus(`失败:${message || "error"}`);
        setVideoAiDebug(`${formatVideoAiDebug(signal)} · 上报失败: ${message || "error"}`);
      } finally {
        videoAiIngesting = false;
      }
    };

    const runVideoAiProbe = async () => {
      if (!selectedDrone || !player || player.paused || player.ended || document.hidden) {
        setVideoAiStatus("待机");
        setVideoAiDebug("AI调试：待机");
        return;
      }
      const streamUrl = sanitizeStreamUrl(selectedDrone?.stream_url || "");
      if (!streamUrl) {
        setVideoAiStatus("无流");
        setVideoAiDebug("AI调试：无流");
        return;
      }
      if (streamUrl !== videoAiLastStreamUrl) {
        videoAiLastStreamUrl = streamUrl;
        videoAiCrossOriginBlocked = false;
      }
      if (streamUrl.startsWith("rtsp:") || streamUrl.startsWith("rtmp:")) {
        setVideoAiStatus("不支持");
        setVideoAiDebug("AI调试：当前流协议不支持浏览器取帧");
        return;
      }
      if (videoAiCrossOriginBlocked) {
        setVideoAiStatus("跨域受限");
        setVideoAiDebug("AI调试：跨域限制，浏览器无法读取像素");
        return;
      }
      let signal = null;
      try {
        signal = inspectVideoFireSignal();
      } catch (error) {
        const msg = String(error?.message || error || "");
        if (msg.toLowerCase().includes("tainted") || msg.includes("cross-origin")) {
          videoAiCrossOriginBlocked = true;
          setVideoAiStatus("跨域受限");
          setVideoAiDebug("AI调试：Canvas tainted（跨域像素读取失败）");
          return;
        }
        setVideoAiStatus("识别异常");
        setVideoAiDebug(`AI调试：识别异常 ${msg || "--"}`);
        return;
      }
      if (!signal) {
        setVideoAiStatus("等待画面");
        setVideoAiDebug("AI调试：等待首帧");
        return;
      }
      if (!signal.hit) {
        setVideoAiStatus(`监测中 ${Math.round(signal.confidence * 100)}%`);
        setVideoAiDebug(`${formatVideoAiDebug(signal)} · 判定: 未命中`);
        return;
      }
      setVideoAiStatus(`火情 ${Math.round(signal.confidence * 100)}%`);
      setVideoAiDebug(`${formatVideoAiDebug(signal)} · 判定: 命中，准备上报`);
      await sendVideoAiDetection(signal);
    };


    const clearPlaybackTimer = () => {
      if (dronePlaybackTimer) {
        clearInterval(dronePlaybackTimer);
        dronePlaybackTimer = null;
      }
    };

    const playbackIntervalMs = () => {
      const speed = Number(playbackSpeed) || 1;
      return clamp(Math.round(900 / speed), 150, 2400);
    };

    const startPlaybackLoop = () => {
      clearPlaybackTimer();
      if (!playbackMode || !playbackRunning) return;
      dronePlaybackTimer = setInterval(() => {
        if (document.hidden || !playbackMode || !playbackRunning) return;
        if (playbackIndex >= telemetryRows.length - 1) {
          playbackRunning = false;
          setPlaybackButtonText();
          clearPlaybackTimer();
          return;
        }
        setPlaybackIndex(playbackIndex + 1, { forceCenter: true });
      }, playbackIntervalMs());
    };

    const setMapTip = (text) => {
      if (mapTipEl) {
        mapTipEl.textContent = text || "--";
      }
    };

    const renderCommandState = (commandState) => {
      if (!commandBarEl || !commandTextEl || !commandMetaEl) return;
      commandStateCache = commandState && typeof commandState === "object" ? { ...commandState } : null;
      commandBarEl.classList.remove("is-idle", "is-dispatched", "is-running", "is-success", "is-failed");
      if (!commandState || typeof commandState !== "object") {
        commandBarEl.classList.add("is-idle");
        commandTextEl.textContent = "指令状态：--";
        commandMetaEl.textContent = "暂无回执";
        if (commandRetryBtn) commandRetryBtn.disabled = true;
        return;
      }
      const status = String(commandState.status || "").toLowerCase();
      const statusText = commandStatusTextMap[status] || commandState.status_text || status || "--";
      const commandType = String(commandState.command_type || "unknown");
      const message = String(commandState.message || "").trim();
      const updatedAt = formatTimeLocal(commandState.updated_at || commandState.issued_at);
      const updatedBy = String(commandState.updated_by || "").trim();
      const reason = String(commandState.reason || "").trim();
      const metaParts = [];
      if (updatedAt && updatedAt !== "--") metaParts.push(updatedAt);
      if (updatedBy) metaParts.push(updatedBy);
      if (reason) metaParts.push(reason);
      if (message) metaParts.push(message);
      commandBarEl.classList.add(`is-${["dispatched", "running", "success", "failed"].includes(status) ? status : "idle"}`);
      commandTextEl.textContent = `指令状态：${statusText} (${commandType})`;
      commandMetaEl.textContent = metaParts.join(" · ") || "回执已更新";
      if (commandRetryBtn) {
        commandRetryBtn.disabled = !(status === "failed" && commandType === "rtl");
      }
    };

    const filteredCommandHistoryRows = () => {
      let rows = Array.isArray(commandHistoryCache) ? [...commandHistoryCache] : [];
      if (commandHistoryFilterStatus) {
        rows = rows.filter((item) => String(item?.status || "").toLowerCase() === commandHistoryFilterStatus);
      }
      if (commandHistoryFilterType) {
        rows = rows.filter((item) => String(item?.command_type || "").toLowerCase() === commandHistoryFilterType);
      }
      return rows;
    };

    const csvEscape = (value) => {
      const text = String(value ?? "");
      return `"${text.replace(/"/g, '""')}"`;
    };

    const exportCommandHistoryCsv = (rows) => {
      const list = Array.isArray(rows) ? rows : [];
      if (!list.length) {
        alert("当前筛选结果为空，无法导出");
        return;
      }
      const header = [
        "command_id",
        "command_type",
        "status",
        "status_text",
        "message",
        "issued_at",
        "updated_at",
        "updated_by",
        "reason",
        "finished_at",
      ];
      const lines = [header.join(",")];
      list.forEach((item) => {
        lines.push(
          [
            item?.command_id,
            item?.command_type,
            item?.status,
            item?.status_text,
            item?.message,
            item?.issued_at,
            item?.updated_at,
            item?.updated_by,
            item?.reason,
            item?.finished_at,
          ]
            .map(csvEscape)
            .join(",")
        );
      });
      const blob = new Blob(["\uFEFF" + lines.join("\r\n")], { type: "text/csv;charset=utf-8;" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      const droneCode = String(selectedDrone?.drone_id || "drone");
      const stamp = new Date().toISOString().replace(/[:.]/g, "-");
      link.href = url;
      link.download = `drone_command_history_${droneCode}_${stamp}.csv`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    };

    const renderCommandHistory = (rows) => {
      const list = Array.isArray(rows) ? rows : [];
      commandHistoryCache = list.slice(0, 20);
      if (!commandHistoryListEl) return;
      const typeSet = new Set(
        commandHistoryCache
          .map((item) => String(item?.command_type || "").toLowerCase())
          .filter((item) => !!item)
      );
      const typeValues = Array.from(typeSet).sort();
      if (commandHistoryTypeFilterEl) {
        const options = ['<option value="">全部类型</option>']
          .concat(typeValues.map((type) => `<option value="${escapeHtml(type)}">${escapeHtml(type)}</option>`))
          .join("");
        commandHistoryTypeFilterEl.innerHTML = options;
        if (commandHistoryFilterType && typeValues.includes(commandHistoryFilterType)) {
          commandHistoryTypeFilterEl.value = commandHistoryFilterType;
        } else {
          commandHistoryFilterType = "";
          commandHistoryTypeFilterEl.value = "";
          localStorage.setItem("droneHistoryFilterType", "");
        }
      }
      const visibleRows = filteredCommandHistoryRows();
      if (!visibleRows.length) {
        commandHistoryListEl.innerHTML =
          commandHistoryCache.length > 0
            ? '<div class="drone-telemetry-empty">当前筛选无结果</div>'
            : '<div class="drone-telemetry-empty">暂无命令历史</div>';
        return;
      }
      commandHistoryListEl.innerHTML = visibleRows
        .map((item) => {
          const status = String(item?.status || "").toLowerCase();
          const statusText = item?.status_text || commandStatusTextMap[status] || status || "--";
          const commandType = String(item?.command_type || "unknown");
          const commandId = String(item?.command_id || "").trim();
          const message = String(item?.message || "").trim();
          const timeText = formatTimeLocal(item?.updated_at || item?.issued_at);
          const by = String(item?.updated_by || "").trim();
          const reason = String(item?.reason || "").trim();
          return `
            <div class="drone-command-history-item">
              <div class="head">
                <span class="status ${escapeHtml(status)}">${escapeHtml(statusText)}</span>
                <span>${escapeHtml(commandType)}</span>
                <span>${escapeHtml(commandId ? `#${commandId.slice(0, 8)}` : "")}</span>
              </div>
              <div class="meta">${escapeHtml([timeText, by, reason].filter(Boolean).join(" · ") || "--")}</div>
              <div class="meta">${escapeHtml(message || "--")}</div>
            </div>
          `;
        })
        .join("");
    };

    const toggleConsoleBtn = (btn, active) => {
      if (!btn) return;
      btn.classList.toggle("is-active", !!active);
    };

    const updateConsoleMeta = () => {
      if (!consoleMetaEl) return;
      consoleMetaEl.textContent = `航点：${missionWaypoints.length} · 禁飞区：${noFlyZones.length}${
        noFlyDraftPoints.length ? ` · 绘制中：${noFlyDraftPoints.length}点` : ""
      }`;
    };

    const resetControlModes = () => {
      isWaypointMode = false;
      isNoFlyMode = false;
      noFlyDraftPoints = [];
      toggleConsoleBtn(waypointToggleBtn, false);
      toggleConsoleBtn(noFlyToggleBtn, false);
      noFlyDraftLine.setPath([]);
      updateConsoleMeta();
    };

    const renderMissionWaypoints = () => {
      if (missionMarkers.length) {
        map.remove(missionMarkers);
        missionMarkers = [];
      }
      const path = [];
      missionWaypoints.forEach((wp, idx) => {
        const lng = Number(wp.longitude);
        const lat = Number(wp.latitude);
        if (!Number.isFinite(lng) || !Number.isFinite(lat)) return;
        path.push([lng, lat]);
        const markerNode = document.createElement("div");
        markerNode.className = "drone-waypoint-pin";
        markerNode.textContent = String(idx + 1);
        const marker = new window.AMap.Marker({
          position: [lng, lat],
          content: markerNode,
          offset: new window.AMap.Pixel(-11, -11),
          zIndex: 170,
        });
        missionMarkers.push(marker);
      });
      if (missionMarkers.length) {
        map.add(missionMarkers);
      }
      missionLine.setPath(path);
      updateConsoleMeta();
    };

    const renderNoFlyZones = () => {
      if (noFlyPolygons.length) {
        map.remove(noFlyPolygons);
        noFlyPolygons = [];
      }
      const overlays = [];
      noFlyZones.forEach((zone) => {
        const points = Array.isArray(zone?.points) ? zone.points : [];
        const path = points
          .map((p) => [Number(p.longitude), Number(p.latitude)])
          .filter((point) => Number.isFinite(point[0]) && Number.isFinite(point[1]));
        if (path.length < 3) return;
        const polygon = new window.AMap.Polygon({
          path,
          strokeColor: "rgba(239, 68, 68, 0.95)",
          strokeWeight: 2,
          strokeOpacity: 1,
          fillColor: "rgba(239, 68, 68, 0.20)",
          fillOpacity: 0.8,
          zIndex: 150,
        });
        overlays.push(polygon);
      });
      noFlyPolygons = overlays;
      if (noFlyPolygons.length) {
        map.add(noFlyPolygons);
      }
      updateConsoleMeta();
    };

    const renderNoFlyDraft = () => {
      const path = noFlyDraftPoints
        .map((p) => [Number(p.longitude), Number(p.latitude)])
        .filter((point) => Number.isFinite(point[0]) && Number.isFinite(point[1]));
      noFlyDraftLine.setPath(path);
      updateConsoleMeta();
    };

    const normalizeWaypoint = (point) => {
      const lat = toNumber(point?.latitude);
      const lng = toNumber(point?.longitude);
      if (lat === null || lng === null) return null;
      if (Math.abs(lat) > 90 || Math.abs(lng) > 180) return null;
      const altitude = toNumber(point?.altitude_m);
      const out = { latitude: Number(lat.toFixed(7)), longitude: Number(lng.toFixed(7)) };
      if (altitude !== null) out.altitude_m = Number(altitude.toFixed(2));
      return out;
    };

    const loadDroneControl = async () => {
      if (!selectedDrone?.drone_id) {
        missionWaypoints = [];
        noFlyZones = [];
        noFlyDraftPoints = [];
        renderMissionWaypoints();
        renderNoFlyZones();
        renderNoFlyDraft();
        resetControlModes();
        return;
      }
      try {
        const payload = await apiFetch(`/api/drone/control/?drone_id=${encodeURIComponent(selectedDrone.drone_id)}`);
        const item = payload?.item || {};
        selectedDrone = {
          ...selectedDrone,
          command_state: item.command_state || null,
          command_history: Array.isArray(item.command_history) ? item.command_history : [],
        };
        renderCommandState(selectedDrone.command_state || null);
        renderCommandHistory(selectedDrone.command_history || []);
        const mission = item.mission || {};
        const rawWps = Array.isArray(mission.waypoints) ? mission.waypoints : [];
        missionWaypoints = rawWps.map(normalizeWaypoint).filter(Boolean);
        const rawZones = Array.isArray(item.no_fly_zones) ? item.no_fly_zones : [];
        noFlyZones = rawZones
          .map((zone, idx) => {
            const points = Array.isArray(zone?.points) ? zone.points.map(normalizeWaypoint).filter(Boolean) : [];
            if (points.length < 3) return null;
            return {
              name: String(zone?.name || `禁飞区${idx + 1}`),
              points: points.map((p) => ({ latitude: p.latitude, longitude: p.longitude })),
            };
          })
          .filter(Boolean);
        noFlyDraftPoints = [];
        renderMissionWaypoints();
        renderNoFlyZones();
        renderNoFlyDraft();
      } catch (error) {
        console.warn("load drone control failed", error);
        setMapTip("控制配置读取失败");
      } finally {
        resetControlModes();
      }
    };

    const saveDroneMission = async () => {
      if (!selectedDrone?.drone_id) return;
      try {
        await putJson("/api/drone/control/", {
          drone_id: selectedDrone.drone_id,
          mission: {
            waypoints: missionWaypoints,
          },
        });
        setMapTip(`航线已保存（${missionWaypoints.length} 航点）`);
      } catch (error) {
        console.error(error);
        alert(`保存航线失败：${error?.data?.error || error.message || "unknown error"}`);
      }
    };

    const saveNoFlyZones = async () => {
      if (!selectedDrone?.drone_id) return;
      try {
        await putJson("/api/drone/control/", {
          drone_id: selectedDrone.drone_id,
          no_fly_zones: noFlyZones,
        });
        setMapTip(`禁飞区已保存（${noFlyZones.length} 区域）`);
      } catch (error) {
        console.error(error);
        alert(`保存禁飞区失败：${error?.data?.error || error.message || "unknown error"}`);
      }
    };

    map.on("click", (event) => {
      if (!selectedDrone) return;
      const lng = Number(event?.lnglat?.getLng?.());
      const lat = Number(event?.lnglat?.getLat?.());
      if (!Number.isFinite(lng) || !Number.isFinite(lat)) return;
      if (isWaypointMode) {
        missionWaypoints.push({ latitude: Number(lat.toFixed(7)), longitude: Number(lng.toFixed(7)) });
        renderMissionWaypoints();
        return;
      }
      if (isNoFlyMode) {
        noFlyDraftPoints.push({ latitude: Number(lat.toFixed(7)), longitude: Number(lng.toFixed(7)) });
        renderNoFlyDraft();
      }
    });

    const hideAlertBanner = () => {
      if (!alertBannerEl) return;
      alertBannerEl.classList.add("hidden");
      alertBannerEl.classList.remove("warning");
      alertBannerEl.textContent = "";
      if (alertBannerTimer) {
        clearTimeout(alertBannerTimer);
        alertBannerTimer = null;
      }
    };

    const showAlertBanner = (text, level = 1) => {
      if (!alertBannerEl) return;
      if (alertBannerTimer) {
        clearTimeout(alertBannerTimer);
        alertBannerTimer = null;
      }
      alertBannerEl.textContent = text || "";
      alertBannerEl.classList.remove("hidden");
      alertBannerEl.classList.toggle("warning", Number(level || 1) >= 2);
      alertBannerTimer = setTimeout(() => {
        hideAlertBanner();
      }, 4200);
    };

    const alertRefreshChoices = new Set([0, 3000, 5000, 10000]);
    if (!alertRefreshChoices.has(alertRefreshMs)) {
      alertRefreshMs = 5000;
    }
    if (alertRefreshIntervalEl) {
      alertRefreshIntervalEl.value = String(alertRefreshMs);
    }

    const getAlertRefreshLabel = (ms) => {
      const value = Number(ms || 0);
      if (!value) return "关闭";
      if (value < 1000) return `${value}ms`;
      if (value % 1000 === 0) return `${value / 1000}秒`;
      return `${(value / 1000).toFixed(1)}秒`;
    };

    const updateAlertRefreshStatus = (text = "") => {
      if (!alertRefreshStatusEl) return;
      const base = `自动刷新：${getAlertRefreshLabel(alertRefreshMs)}`;
      if (text) {
        alertRefreshStatusEl.textContent = `${base} · ${text}`;
        return;
      }
      if (!alertLastRefreshAt) {
        alertRefreshStatusEl.textContent = base;
        return;
      }
      alertRefreshStatusEl.textContent = `${base} · 最近刷新 ${alertLastRefreshAt}`;
    };

    const resetAlertAutoRefreshTimer = () => {
      if (droneAlertsTimer) {
        clearInterval(droneAlertsTimer);
        droneAlertsTimer = null;
      }
      if (!selectedDrone || !selectedDrone.drone_id || alertRefreshMs <= 0) {
        updateAlertRefreshStatus(alertRefreshMs <= 0 ? "已停止" : "未选择无人机");
        return;
      }
      updateAlertRefreshStatus();
      droneAlertsTimer = setInterval(() => {
        if (document.hidden || !selectedDrone || playbackMode) return;
        fetchLinkedAlerts({ source: "timer" }).catch(console.error);
      }, alertRefreshMs);
    };

    const setAlertConfigTip = (text = "", isError = false) => {
      if (!alertConfigTipEl) return;
      alertConfigTipEl.textContent = text || "";
      alertConfigTipEl.style.color = isError ? "#b42318" : "";
    };

    const applyAlertConfigToForm = (config) => {
      if (!config || typeof config !== "object") return;
      if (alertMinConfEl) alertMinConfEl.value = String(config.min_conf ?? "");
      if (alertMinHitsEl) alertMinHitsEl.value = String(config.min_hits ?? "");
      if (alertHitWindowEl) alertHitWindowEl.value = String(config.hit_window_seconds ?? "");
      if (alertCooldownEl) alertCooldownEl.value = String(config.cooldown_seconds ?? "");
    };

    const readAlertConfigFromForm = () => {
      const minConf = Number(alertMinConfEl?.value || "");
      const minHits = Number(alertMinHitsEl?.value || "");
      const hitWindow = Number(alertHitWindowEl?.value || "");
      const cooldown = Number(alertCooldownEl?.value || "");
      if (!(minConf >= 0.01 && minConf <= 0.99)) throw new Error("最小置信度需在 0.01~0.99");
      if (!(minHits >= 1 && minHits <= 12)) throw new Error("连续命中需在 1~12");
      if (!(hitWindow >= 1 && hitWindow <= 120)) throw new Error("判稳窗口需在 1~120 秒");
      if (!(cooldown >= 1 && cooldown <= 3600)) throw new Error("冷却需在 1~3600 秒");
      return {
        min_conf: Number(minConf.toFixed(2)),
        min_hits: Math.round(minHits),
        hit_window_seconds: Math.round(hitWindow),
        cooldown_seconds: Math.round(cooldown),
      };
    };

    const toggleAlertConfigEditable = () => {
      const disabled = !canSaveDroneAlertConfig;
      [alertMinConfEl, alertMinHitsEl, alertHitWindowEl, alertCooldownEl, alertConfigSaveBtn].forEach((el) => {
        if (!el) return;
        el.disabled = disabled;
      });
      if (alertConfigResetBtn) {
        alertConfigResetBtn.disabled = false;
      }
    };

    const loadDroneAlertConfig = async () => {
      if (!alertConfigTipEl) return;
      try {
        const payload = await apiFetch("/api/drone/alert-config/");
        droneAlertConfig = payload?.config || null;
        droneAlertDefaults = payload?.defaults || null;
        canSaveDroneAlertConfig = !!payload?.can_save;
        applyAlertConfigToForm(droneAlertConfig);
        toggleAlertConfigEditable();
        const saveText = canSaveDroneAlertConfig ? "可保存" : "只读（需管理员）";
        setAlertConfigTip(`规则已加载 · ${saveText}`);
      } catch (error) {
        console.error(error);
        setAlertConfigTip("规则加载失败", true);
      }
    };

    const saveDroneAlertConfig = async () => {
      if (!canSaveDroneAlertConfig) {
        setAlertConfigTip("当前账号无保存权限", true);
        return;
      }
      try {
        const config = readAlertConfigFromForm();
        if (alertConfigSaveBtn) alertConfigSaveBtn.disabled = true;
        const payload = await postJson("/api/drone/alert-config/", { config });
        droneAlertConfig = payload?.config || config;
        droneAlertDefaults = payload?.defaults || droneAlertDefaults;
        applyAlertConfigToForm(droneAlertConfig);
        setAlertConfigTip("规则已保存，后续遥测实时生效");
      } catch (error) {
        console.error(error);
        setAlertConfigTip(error?.message || error?.data?.error || "规则保存失败", true);
      } finally {
        toggleAlertConfigEditable();
      }
    };

    const resetDroneAlertConfigForm = () => {
      const fallback = droneAlertDefaults || droneAlertConfig;
      if (!fallback) {
        setAlertConfigTip("暂无默认规则可恢复", true);
        return;
      }
      applyAlertConfigToForm(fallback);
      setAlertConfigTip("已恢复默认值，点击“保存规则”后生效");
    };

    const setFormError = (text) => {
      if (!formErrorEl) return;
      if (!text) {
        formErrorEl.classList.add("hidden");
        formErrorEl.textContent = "";
        return;
      }
      formErrorEl.classList.remove("hidden");
      formErrorEl.textContent = text;
    };

    const applyDroneMeta = (drone) => {
      if (!drone) {
        if (statusEl) statusEl.textContent = "--";
        if (batteryEl) batteryEl.textContent = "--";
        if (pilotEl) pilotEl.textContent = "--";
        if (lastSeenEl) lastSeenEl.textContent = "--";
        if (playerTitle) playerTitle.textContent = "未选择无人机";
        if (streamMetaEl) streamMetaEl.textContent = "流地址：--";
        loadStream(player, mjpeg, "", tip);
        streamQualitySnapshot = null;
        resetStreamStatsPanel();
        videoAiLastStreamUrl = "";
        videoAiCrossOriginBlocked = false;
        setVideoAiStatus("待机");
        renderCommandState(null);
        renderCommandHistory([]);
        return;
      }
      const status = String(drone.status || "").toLowerCase();
      if (statusEl) {
        statusEl.textContent = statusTextMap[status] || "--";
        statusEl.classList.remove("online", "offline", "warning");
        if (status === "online") statusEl.classList.add("online");
        if (status === "offline") statusEl.classList.add("offline");
        if (status === "fault") statusEl.classList.add("warning");
      }
      if (batteryEl) {
        const battery = toNumber(drone.battery_pct);
        batteryEl.textContent = battery === null ? "--" : `${battery.toFixed(1)}%`;
      }
      if (pilotEl) {
        pilotEl.textContent = String(drone.pilot_name || "--");
      }
      if (lastSeenEl) {
        lastSeenEl.textContent = formatTimeLocal(drone.last_seen);
      }
      if (playerTitle) {
        playerTitle.textContent = `${drone.name || "--"} · ${drone.drone_id || "--"}`;
      }
      const streamUrl = sanitizeStreamUrl(drone.stream_url || "");
      if (streamMetaEl) {
        streamMetaEl.textContent = streamUrl ? `流地址：${streamUrl}` : "流地址：--";
      }
      if (streamUrl !== videoAiLastStreamUrl) {
        videoAiCrossOriginBlocked = false;
        setVideoAiStatus(streamUrl ? "监测中" : "无流");
        setVideoAiDebug(streamUrl ? "AI调试：切换视频流，等待采样..." : "AI调试：无流");
      }
      loadStream(player, mjpeg, streamUrl, tip);
      streamQualitySnapshot = null;
      updateStreamStats();
      renderCommandState(drone.command_state || null);
      renderCommandHistory(drone.command_history || []);
    };

    const renderTelemetryRows = (rows) => {
      if (!telemetryListEl) return;
      if (!rows || !rows.length) {
        telemetryListEl.innerHTML = '<div class="drone-telemetry-empty">暂无遥测数据</div>';
        return;
      }
      const latestRows = rows.slice(-16).reverse();
      telemetryListEl.innerHTML = latestRows
        .map((row) => {
          const lat = toNumber(row.latitude);
          const lng = toNumber(row.longitude);
          const speed = toNumber(row.speed_mps);
          const alt = toNumber(row.altitude_m);
          const battery = toNumber(row.battery_pct);
          return `
            <div class="drone-telemetry-item">
              <div class="drone-telemetry-title">${escapeHtml(formatTimeLocal(row.captured_at))}</div>
              <div class="drone-telemetry-meta">经纬度：${lng === null ? "--" : lng.toFixed(6)}, ${
            lat === null ? "--" : lat.toFixed(6)
          }</div>
              <div class="drone-telemetry-meta">高度：${alt === null ? "--" : `${alt.toFixed(1)}m`} · 速度：${
            speed === null ? "--" : `${speed.toFixed(1)}m/s`
          }</div>
              <div class="drone-telemetry-meta">电量：${battery === null ? "--" : `${battery.toFixed(
            1
          )}%`} · 来源：${escapeHtml(row.source || "--")}</div>
            </div>
          `;
        })
        .join("");
    };

    const clearAlertGraphics = () => {
      if (alertMarkers.length) {
        map.remove(alertMarkers);
        alertMarkers = [];
      }
      if (activeAlertCircle) {
        map.remove(activeAlertCircle);
        activeAlertCircle = null;
      }
      alertLookup = new Map();
    };

    const highlightAlertOnMap = (eventId) => {
      const item = alertLookup.get(String(eventId));
      if (!item) return;
      const lng = toNumber(item.device_longitude);
      const lat = toNumber(item.device_latitude);
      if (lng === null || lat === null) return;
      const point = [lng, lat];
      map.setZoomAndCenter(Math.max(16, map.getZoom()), point);
      if (activeAlertCircle) {
        map.remove(activeAlertCircle);
        activeAlertCircle = null;
      }
      activeAlertCircle = new window.AMap.Circle({
        center: point,
        radius: 65,
        fillColor: "rgba(239, 68, 68, 0.16)",
        fillOpacity: 0.7,
        strokeColor: "rgba(239, 68, 68, 0.8)",
        strokeWeight: 2,
        zIndex: 210,
      });
      map.add(activeAlertCircle);
      activeAlertEventId = String(eventId);
      if (alertListEl) {
        alertListEl.querySelectorAll(".drone-alert-item").forEach((row) => {
          row.classList.toggle("is-active", row.dataset.eventId === activeAlertEventId);
        });
      }
    };

    const normalizeAlertId = (value) => String(value || "").trim();

    const syncSelectedAlertIds = () => {
      const visibleSet = new Set(alertVisibleIds);
      alertSelectedIds = new Set(
        Array.from(alertSelectedIds).filter((eventId) => visibleSet.has(normalizeAlertId(eventId)))
      );
    };

    const updateAlertSelectionUi = () => {
      syncSelectedAlertIds();
      const selectedCount = alertSelectedIds.size;
      const visibleCount = alertVisibleIds.length;
      if (alertSelectedCountEl) {
        alertSelectedCountEl.textContent = `已选 ${selectedCount} 条`;
      }
      if (alertSelectAllEl) {
        alertSelectAllEl.checked = visibleCount > 0 && selectedCount === visibleCount;
        alertSelectAllEl.indeterminate = selectedCount > 0 && selectedCount < visibleCount;
      }
      const disabled = selectedCount <= 0;
      if (alertBatchConfirmBtn) alertBatchConfirmBtn.disabled = disabled;
      if (alertBatchFalseBtn) alertBatchFalseBtn.disabled = disabled;
      if (alertBatchDeleteBtn) alertBatchDeleteBtn.disabled = disabled;
    };

    const getAlertStatus = (item) => {
      if (item?.acknowledged) {
        if (item?.is_false_alarm) {
          return { text: "已标误报", className: "false" };
        }
        return { text: "已确认", className: "" };
      }
      return { text: "待处置", className: "" };
    };

    const getAlertGroupLabel = (item) => {
      if (alertGroupBy === "level") {
        return levelLabels[item?.level] || `等级${item?.level || "--"}`;
      }
      if (alertGroupBy === "type") {
        return typeLabels[item?.event_type] || item?.event_type || "告警";
      }
      return "联动告警";
    };

    const buildAlertItemHtml = (item, newIds) => {
      const eventId = normalizeAlertId(item?.event_id);
      const eventType = typeLabels[item?.event_type] || item?.event_type || "告警";
      const levelText = levelLabels[item?.level] || `等级${item?.level || "--"}`;
      const distance = toNumber(item?.distance_m);
      const selected = alertSelectedIds.has(eventId);
      const status = getAlertStatus(item);
      const statusClass = status.className ? ` ${status.className}` : "";
      const activeClass = activeAlertEventId && activeAlertEventId === eventId ? " is-active" : "";
      return `
        <div class="drone-alert-item ${newIds.has(eventId) ? "is-new" : ""}${activeClass}" data-event-id="${eventId}">
          <div class="drone-alert-item-head">
            <label class="drone-alert-check">
              <input class="js-drone-alert-check" type="checkbox" data-event-id="${eventId}" ${selected ? "checked" : ""} />
              选择
            </label>
            <span class="drone-alert-status-badge${statusClass}">${escapeHtml(status.text)}</span>
          </div>
          <div class="drone-alert-title">${escapeHtml(eventType)} · ${escapeHtml(levelText)}</div>
          <div class="drone-alert-meta">${escapeHtml(formatTimeLocal(item?.occurred_at))}</div>
          <div class="drone-alert-meta">设备：${safeText(item?.device_name, "--")} · 距离：${
        distance === null ? "--" : `${distance.toFixed(1)}m`
      }</div>
          <div class="drone-alert-meta">对象：${safeText(item?.object_label, "--")} · 辖区：${safeText(
        item?.region_name,
        "--"
      )}</div>
          <div class="drone-alert-actions">
            <button class="drone-alert-link js-drone-alert-focus" data-event-id="${eventId}" type="button">地图定位</button>
            <a class="drone-alert-link js-drone-alert-open" data-event-id="${eventId}" href="/alerts/?ids=${encodeURIComponent(
        eventId
      )}" target="_blank" rel="noreferrer">告警详情</a>
          </div>
        </div>
      `;
    };

    const groupAlertItems = (items) => {
      if (alertGroupBy === "none") {
        return [{ key: "all", label: "联动告警", items }];
      }
      const groups = [];
      const indexMap = new Map();
      items.forEach((item) => {
        const label = getAlertGroupLabel(item);
        const key = `${alertGroupBy}:${label}`;
        if (!indexMap.has(key)) {
          indexMap.set(key, groups.length);
          groups.push({ key, label, items: [] });
        }
        groups[indexMap.get(key)].items.push(item);
      });
      return groups;
    };

    const renderAlerts = (items, options = {}) => {
      if (!alertListEl) return;
      const newIds = new Set((options.newIds || []).map((item) => String(item)));
      latestAlertItems = Array.isArray(items) ? [...items] : [];
      latestAlertNewIds = new Set(newIds);
      clearAlertGraphics();
      if (!items || !items.length) {
        alertVisibleIds = [];
        alertSelectedIds = new Set();
        activeAlertEventId = null;
        updateAlertSelectionUi();
        alertListEl.innerHTML = '<div class="drone-telemetry-empty">暂无联动告警</div>';
        return;
      }

      items.forEach((item) => {
        alertLookup.set(String(item.event_id), item);
        const lng = toNumber(item.device_longitude);
        const lat = toNumber(item.device_latitude);
        if (lng === null || lat === null) return;
        const markerInstance = new window.AMap.CircleMarker({
          center: [lng, lat],
          radius: 8,
          strokeColor: "#ffffff",
          strokeWeight: 2,
          fillColor: Number(item.level || 1) >= 3 ? "#ef4444" : Number(item.level || 1) === 2 ? "#f97316" : "#fbbf24",
          fillOpacity: 0.9,
          zIndex: 205,
        });
        markerInstance.setMap(map);
        markerInstance.on("click", () => {
          highlightAlertOnMap(item.event_id);
        });
        alertMarkers.push(markerInstance);
      });

      const idList = items
        .map((item) => normalizeAlertId(item?.event_id))
        .filter((eventId) => !!eventId);
      alertVisibleIds = idList;
      if (activeAlertEventId && !alertVisibleIds.includes(activeAlertEventId)) {
        activeAlertEventId = null;
      }
      syncSelectedAlertIds();

      const groups = groupAlertItems(items);
      if (alertGroupBy === "none") {
        alertListEl.innerHTML = groups[0].items.map((item) => buildAlertItemHtml(item, newIds)).join("");
      } else {
        alertListEl.innerHTML = groups
          .map((group) => {
            const collapsed = !!alertGroupCollapsed[group.key];
            return `
              <section class="drone-alert-group ${collapsed ? "is-collapsed" : ""}" data-group-key="${escapeHtml(
              group.key
            )}">
                <button class="drone-alert-group-head js-drone-alert-group-toggle" type="button" data-group-key="${escapeHtml(
                  group.key
                )}">
                  <span>${escapeHtml(group.label)}</span>
                  <span class="drone-alert-group-count">${group.items.length} 条 ${collapsed ? "展开" : "收起"}</span>
                </button>
                <div class="drone-alert-group-body">
                  ${group.items.map((item) => buildAlertItemHtml(item, newIds)).join("")}
                </div>
              </section>
            `;
          })
          .join("");
      }
      updateAlertSelectionUi();
    };

    const rerenderAlerts = () => {
      renderAlerts(latestAlertItems, { newIds: Array.from(latestAlertNewIds) });
    };

    const applyAlertBatchAction = async (action) => {
      const ids = Array.from(alertSelectedIds).map((item) => Number(item)).filter((item) => Number.isFinite(item));
      if (!ids.length) {
        showAlertBanner("请先勾选要处置的告警", 2);
        return;
      }
      if (action === "delete") {
        const ok = window.confirm(`确认删除已选 ${ids.length} 条告警记录？`);
        if (!ok) return;
      }
      try {
        if (alertBatchConfirmBtn) alertBatchConfirmBtn.disabled = true;
        if (alertBatchFalseBtn) alertBatchFalseBtn.disabled = true;
        if (alertBatchDeleteBtn) alertBatchDeleteBtn.disabled = true;
        await postJson("/api/events/batch/", { action, ids });
        const actionText =
          action === "delete" ? "删除" : action === "false_alarm" ? "标记误报" : "确认处置";
        showAlertBanner(`已完成${actionText}：${ids.length} 条`, action === "false_alarm" ? 2 : 1);
        alertSelectedIds = new Set();
        await fetchLinkedAlerts({ source: "batch" });
      } catch (error) {
        console.error(error);
        showAlertBanner(`批量处置失败：${error?.data?.error || error.message || "unknown error"}`, 2);
      } finally {
        updateAlertSelectionUi();
      }
    };

    const setPlaybackButtonText = () => {
      if (!playbackToggleBtn) return;
      if (!playbackMode) {
        playbackToggleBtn.textContent = "开始回放";
        return;
      }
      playbackToggleBtn.textContent = playbackRunning ? "暂停回放" : "继续回放";
    };

    const setPlaybackCurrentText = (row) => {
      if (!playbackCurrentEl) return;
      if (!row) {
        playbackCurrentEl.textContent = "--";
        return;
      }
      const lat = toNumber(row.latitude);
      const lng = toNumber(row.longitude);
      playbackCurrentEl.textContent = `当前：${formatTimeLocal(row.captured_at)} · ${
        lng === null || lat === null ? "--" : `${lng.toFixed(6)}, ${lat.toFixed(6)}`
      }`;
    };

    const updatePlaybackRange = () => {
      if (!playbackSlider) return;
      if (!telemetryRows.length) {
        playbackSlider.min = "0";
        playbackSlider.max = "0";
        playbackSlider.value = "0";
        if (playbackStartEl) playbackStartEl.textContent = "--";
        if (playbackEndEl) playbackEndEl.textContent = "--";
        setPlaybackCurrentText(null);
        return;
      }
      playbackSlider.min = "0";
      playbackSlider.max = String(telemetryRows.length - 1);
      playbackIndex = clamp(playbackIndex, 0, telemetryRows.length - 1);
      playbackSlider.value = String(playbackIndex);
      if (playbackStartEl) playbackStartEl.textContent = formatTimeLocal(telemetryRows[0].captured_at);
      if (playbackEndEl) {
        playbackEndEl.textContent = formatTimeLocal(telemetryRows[telemetryRows.length - 1].captured_at);
      }
      setPlaybackCurrentText(telemetryRows[playbackIndex]);
    };

    const runMarkerPulse = () => {
      if (markerAnimTimer) {
        clearTimeout(markerAnimTimer);
        markerAnimTimer = null;
      }
      if (window.AMap) {
        const bounceAnim =
          window.AMap.Animation && window.AMap.Animation.BOUNCE
            ? window.AMap.Animation.BOUNCE
            : "AMAP_ANIMATION_BOUNCE";
        marker.setAnimation(bounceAnim);
        markerAnimTimer = setTimeout(() => {
          marker.setAnimation(null);
          markerAnimTimer = null;
        }, 1200);
      }
    };

    const applyRealtimePath = (forceCenter = false) => {
      if (!selectedDrone) {
        trail.setPath([]);
        marker.setPosition([116.397428, 39.90923]);
        hasCentered = false;
        setMapTip("未选择无人机");
        return;
      }
      const coords = telemetryRows
        .map((row) => [toNumber(row.longitude), toNumber(row.latitude)])
        .filter((point) => point[0] !== null && point[1] !== null);
      if (!coords.length) {
        const homeLng = toNumber(selectedDrone.home_longitude);
        const homeLat = toNumber(selectedDrone.home_latitude);
        if (homeLng !== null && homeLat !== null) {
          const homePos = [homeLng, homeLat];
          marker.setPosition(homePos);
          trail.setPath([]);
          if (forceCenter || !hasCentered) {
            map.setZoomAndCenter(15, homePos);
            hasCentered = true;
          }
          setMapTip("当前显示无人机预置位置");
          runMarkerPulse();
          return;
        }
        marker.setPosition([116.397428, 39.90923]);
        trail.setPath([]);
        setMapTip("暂无轨迹数据");
        return;
      }
      const latest = coords[coords.length - 1];
      trail.setPath(coords);
      marker.setPosition(latest);
      if (forceCenter || !hasCentered) {
        map.setZoomAndCenter(Math.max(16, map.getZoom()), latest);
        hasCentered = true;
      } else {
        map.setCenter(latest, true);
      }
      setMapTip(`实时轨迹：${coords.length} 点`);
      runMarkerPulse();
    };

    const setPlaybackIndex = (index, { forceCenter = false } = {}) => {
      if (!telemetryRows.length) return;
      playbackIndex = clamp(index, 0, telemetryRows.length - 1);
      if (playbackSlider) {
        playbackSlider.value = String(playbackIndex);
      }
      const rows = telemetryRows.slice(0, playbackIndex + 1);
      const coords = rows
        .map((row) => [toNumber(row.longitude), toNumber(row.latitude)])
        .filter((point) => point[0] !== null && point[1] !== null);
      if (!coords.length) return;
      const latest = coords[coords.length - 1];
      trail.setPath(coords);
      marker.setPosition(latest);
      if (forceCenter || !hasCentered) {
        map.setZoomAndCenter(Math.max(16, map.getZoom()), latest);
        hasCentered = true;
      } else {
        map.setCenter(latest, true);
      }
      setPlaybackCurrentText(telemetryRows[playbackIndex]);
      setMapTip(`轨迹回放：${playbackIndex + 1}/${telemetryRows.length}`);
    };

    const enterPlayback = (startRunning = true) => {
      if (!telemetryRows.length) {
        alert("暂无轨迹数据，无法回放");
        return;
      }
      playbackMode = true;
      playbackRunning = Boolean(startRunning);
      if (playbackIndex >= telemetryRows.length) {
        playbackIndex = 0;
      }
      setPlaybackButtonText();
      setPlaybackIndex(playbackIndex, { forceCenter: true });
      startPlaybackLoop();
    };

    const exitPlaybackToLive = (forceCenter = true) => {
      playbackMode = false;
      playbackRunning = false;
      clearPlaybackTimer();
      setPlaybackButtonText();
      updatePlaybackRange();
      applyRealtimePath(forceCenter);
    };

    const fetchLinkedAlerts = async (options = {}) => {
      if (!selectedDrone || !selectedDrone.drone_id) {
        alertHeadEventId = null;
        alertKnownIds = new Set();
        alertLastRefreshAt = "";
        updateAlertRefreshStatus("未选择无人机");
        hideAlertBanner();
        renderAlerts([]);
        return;
      }
      if (alertFetching) return;
      alertFetching = true;
      try {
        const radius = clamp(Number(alertRadiusEl?.value || 2500), 100, 10000);
        const payload = await apiFetch(
          `/api/drone/alerts/linked/?drone_id=${encodeURIComponent(
            selectedDrone.drone_id
          )}&radius_m=${radius}&limit=20`
        );
        const items = payload.items || [];
        const nextKnownIds = new Set(items.map((item) => String(item.event_id || "")));
        const newIds = items
          .map((item) => String(item.event_id || ""))
          .filter((id) => id && !alertKnownIds.has(id));
        const currentHead = items.length ? String(items[0].event_id || "") : "";
        const hasNew = !!currentHead && !!alertHeadEventId && currentHead !== alertHeadEventId;
        renderAlerts(items, { newIds });
        alertKnownIds = nextKnownIds;
        alertLastRefreshAt = formatTimeLocal(new Date().toISOString());
        updateAlertRefreshStatus();
        if (!items.length) {
          alertHeadEventId = null;
          alertKnownIds = new Set();
          hideAlertBanner();
          return;
        }
        if (hasNew || newIds.length) {
          const head = items[0] || {};
          const level = Number(head.level || 1);
          const eventType = typeLabels[head.event_type] || head.event_type || "告警";
          const deviceName = safeText(head.device_name, "--");
          showAlertBanner(`新告警：${eventType} · ${deviceName}`, level);
          if (autoFocusNewAlert) {
            highlightAlertOnMap(head.event_id);
          }
        }
        alertHeadEventId = currentHead || null;
      } catch (error) {
        console.error(error);
        updateAlertRefreshStatus("刷新失败");
        showAlertBanner("告警联动更新失败，请稍后重试", 2);
        renderAlerts([]);
      } finally {
        alertFetching = false;
      }
    };

    const applyDemoScenario = async () => {
      if (!selectedDrone?.drone_id) {
        alert("请先选择无人机设备");
        return;
      }
      const scenario = String(sceneSelectEl?.value || "").trim().toLowerCase();
      if (!scenario) {
        alert("请先选择场景");
        return;
      }
      const textLabel = scenarioLabelMap[scenario] || scenario;
      try {
        if (sceneApplyBtn) sceneApplyBtn.disabled = true;
        const payload = await postJson("/api/drone/demo-scenario/", {
          drone_id: selectedDrone.drone_id,
          scenario,
        });
        if (payload?.drone && typeof payload.drone === "object") {
          selectedDrone = { ...selectedDrone, ...payload.drone };
        }
        applyDroneMeta(selectedDrone);
        await fetchAndRenderTelemetry(true);
        await fetchLinkedAlerts();
        showAlertBanner(`已切换${textLabel}场景，右侧已注入联动告警`, 2);
      } catch (error) {
        console.error(error);
        alert(`场景切换失败：${error?.data?.error || error.message || "unknown error"}`);
      } finally {
        if (sceneApplyBtn) sceneApplyBtn.disabled = false;
      }
    };

    const fetchAndRenderTelemetry = async (forceCenter = false) => {
      if (!selectedDrone || !selectedDrone.drone_id) return;
      try {
        const payload = await apiFetch(
          `/api/drone/telemetry/latest/?drone_id=${encodeURIComponent(selectedDrone.drone_id)}&limit=360`
        );
        if (payload?.drone) {
          selectedDrone = { ...selectedDrone, ...payload.drone };
        }
        telemetryRows = payload?.items || [];
        applyDroneMeta(selectedDrone);
        renderTelemetryRows(telemetryRows);
        updatePlaybackRange();
        if (playbackMode) {
          setPlaybackIndex(playbackIndex, { forceCenter });
        } else {
          applyRealtimePath(forceCenter);
        }
      } catch (error) {
        console.error(error);
        setMapTip("轨迹加载失败，请稍后重试");
      }
    };

    const mergeLiveLatest = (latest) => {
      if (!latest) return false;
      const latestId = Number(latest.id || 0);
      if (!latestId) return false;
      if (!telemetryRows.length) {
        telemetryRows = [{ ...latest }];
        return true;
      }
      const tail = telemetryRows[telemetryRows.length - 1];
      if (Number(tail?.id || 0) === latestId) {
        telemetryRows[telemetryRows.length - 1] = { ...tail, ...latest };
        return true;
      }
      telemetryRows.push({ ...latest });
      if (telemetryRows.length > 360) {
        telemetryRows = telemetryRows.slice(-360);
      }
      return true;
    };

    const closeLiveSocket = () => {
      if (!droneLiveSocket) return;
      try {
        droneLiveSocket._manualClose = true;
        droneLiveSocket.close();
      } catch (error) {
        console.warn("close drone live socket failed", error);
      }
      droneLiveSocket = null;
    };

    const closeLiveStream = () => {
      if (!droneLiveEventSource) return;
      try {
        droneLiveEventSource.close();
      } catch (error) {
        console.warn("close drone live event source failed", error);
      }
      droneLiveEventSource = null;
    };

    const applyLivePayload = (payload) => {
      if (!selectedDrone || payload?.drone_id !== selectedDrone.drone_id) return;
      if (payload.drone) {
        selectedDrone = { ...selectedDrone, ...payload.drone };
        applyDroneMeta(selectedDrone);
      }
      if (mergeLiveLatest(payload.latest)) {
        renderTelemetryRows(telemetryRows);
        updatePlaybackRange();
        if (!playbackMode) {
          applyRealtimePath(false);
        }
      }
      liveMessageCount += 1;
      if (liveMessageCount % 3 === 0) {
        fetchLinkedAlerts({ source: "live" }).catch(console.error);
      }
    };

    const buildDroneWebSocketUrl = (droneId) => {
      const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
      return `${protocol}//${window.location.host}/ws/drone/${encodeURIComponent(droneId)}/`;
    };

    const openLiveStream = () => {
      if (!window.EventSource || !selectedDrone?.drone_id) return;
      closeLiveSocket();
      closeLiveStream();
      const url = `/api/drone/telemetry/live/?drone_id=${encodeURIComponent(
        selectedDrone.drone_id
      )}&interval=2`;
      const source = new window.EventSource(url);
      droneLiveEventSource = source;
      source.addEventListener("telemetry", (event) => {
        try {
          const payload = JSON.parse(event.data || "{}") || {};
          applyLivePayload(payload);
        } catch (error) {
          console.warn("parse drone live telemetry failed", error);
        }
      });
      source.onerror = () => {
        try {
          source.close();
        } catch (error) {
          console.warn("close drone source onerror failed", error);
        }
        if (droneLiveEventSource === source) {
          droneLiveEventSource = null;
        }
      };
    };

    const openLiveSocket = () => {
      if (!window.WebSocket || !selectedDrone?.drone_id) return false;
      closeLiveStream();
      closeLiveSocket();
      let hasOpened = false;
      let socket = null;
      try {
        socket = new window.WebSocket(buildDroneWebSocketUrl(selectedDrone.drone_id));
      } catch (error) {
        console.warn("open drone websocket failed", error);
        return false;
      }
      droneLiveSocket = socket;
      socket.onopen = () => {
        hasOpened = true;
      };
      socket.onmessage = (event) => {
        try {
          const message = JSON.parse(event.data || "{}") || {};
          if (message.type !== "telemetry") return;
          applyLivePayload(message.payload || {});
        } catch (error) {
          console.warn("parse drone websocket telemetry failed", error);
        }
      };
      socket.onerror = () => {
        if (!hasOpened && droneLiveSocket === socket) {
          droneLiveSocket = null;
          if (window.EventSource) {
            openLiveStream();
          }
        }
      };
      socket.onclose = () => {
        const shouldFallback = !socket._manualClose && !hasOpened;
        if (droneLiveSocket === socket) {
          droneLiveSocket = null;
        }
        if (shouldFallback && window.EventSource) {
          openLiveStream();
        }
      };
      return true;
    };

    const ensureLiveChannel = () => {
      if (!selectedDrone?.drone_id) return;
      const sseReady =
        !!droneLiveEventSource &&
        (droneLiveEventSource.readyState === 0 || droneLiveEventSource.readyState === 1);
      if (sseReady) return;
      const wsReady =
        !!droneLiveSocket &&
        (droneLiveSocket.readyState === window.WebSocket.OPEN ||
          droneLiveSocket.readyState === window.WebSocket.CONNECTING);
      if (wsReady) return;
      if (window.WebSocket && openLiveSocket()) return;
      if (!window.EventSource) return;
      openLiveStream();
    };

    const setSelectedDrone = async (droneId, { forceCenter = true } = {}) => {
      closeLiveStream();
      closeLiveSocket();
      selectedDrone = droneItems.find((item) => item.drone_id === droneId) || null;
      liveMessageCount = 0;
      alertHeadEventId = null;
      alertKnownIds = new Set();
      alertLastRefreshAt = "";
      hideAlertBanner();
      hasCentered = false;
      telemetryRows = [];
      playbackMode = false;
      playbackRunning = false;
      playbackIndex = 0;
      clearPlaybackTimer();
      setPlaybackButtonText();
      if (deviceSelectEl) {
        deviceSelectEl.value = selectedDrone?.drone_id || "";
      }
      localStorage.setItem("droneSelectedId", selectedDrone?.drone_id || "");
      applyDroneMeta(selectedDrone);
      renderTelemetryRows([]);
      renderAlerts([]);
      updatePlaybackRange();
      if (!selectedDrone) {
        closeLiveStream();
        closeLiveSocket();
        missionWaypoints = [];
        noFlyZones = [];
        noFlyDraftPoints = [];
        renderMissionWaypoints();
        renderNoFlyZones();
        renderNoFlyDraft();
        resetControlModes();
        trail.setPath([]);
        marker.setPosition([116.397428, 39.90923]);
        setMapTip("暂无无人机设备，请先创建");
        resetAlertAutoRefreshTimer();
        return;
      }
      await fetchAndRenderTelemetry(forceCenter);
      await fetchLinkedAlerts();
      resetAlertAutoRefreshTimer();
      await loadDroneControl();
      ensureLiveChannel();
    };

    const renderRegionOptions = () => {
      if (!fieldRegion) return;
      fieldRegion.innerHTML =
        '<option value="">未绑定辖区</option>' +
        regionItems
          .map((item) => `<option value="${item.id}">${escapeHtml(item.name || `辖区#${item.id}`)}</option>`)
          .join("");
    };

    const loadRegions = async () => {
      try {
        const payload = await apiFetch("/api/regions/");
        regionItems = payload.items || [];
      } catch (error) {
        console.warn("load regions failed", error);
        regionItems = [];
      }
      renderRegionOptions();
    };

    const loadDrones = async (preferDroneId = "") => {
      const payload = await apiFetch("/api/drone/devices/");
      droneItems = payload?.items || [];
      if (deviceSelectEl) {
        const rememberId = localStorage.getItem("droneSelectedId") || "";
        const current = deviceSelectEl.value || "";
        const targetId =
          (preferDroneId && droneItems.some((item) => item.drone_id === preferDroneId) && preferDroneId) ||
          (rememberId && droneItems.some((item) => item.drone_id === rememberId) && rememberId) ||
          (current && droneItems.some((item) => item.drone_id === current) && current) ||
          (droneItems[0]?.drone_id || "");
        deviceSelectEl.innerHTML =
          '<option value="">选择无人机</option>' +
          droneItems
            .map(
              (item) =>
                `<option value="${escapeHtml(item.drone_id || "")}">${escapeHtml(
                  item.name || item.drone_id || "无人机"
                )} (${escapeHtml(item.drone_id || "--")})</option>`
            )
            .join("");
        await setSelectedDrone(targetId, { forceCenter: true });
      }
    };

    const openModal = (mode) => {
      if (!modalEl || !formEl) return;
      setFormError("");
      formEl.dataset.mode = mode;
      if (modalTitleEl) modalTitleEl.textContent = mode === "edit" ? "编辑无人机" : "新增无人机";
      if (mode === "edit") {
        if (!selectedDrone) {
          alert("请先选择无人机");
          return;
        }
        if (fieldInternalId) fieldInternalId.value = selectedDrone.id || "";
        if (fieldDroneId) fieldDroneId.value = selectedDrone.drone_id || "";
        if (fieldName) fieldName.value = selectedDrone.name || "";
        if (fieldStatus) fieldStatus.value = selectedDrone.status || "offline";
        if (fieldRegion) fieldRegion.value = selectedDrone.region_id || "";
        if (fieldPilot) fieldPilot.value = selectedDrone.pilot_name || "";
        if (fieldStream) fieldStream.value = selectedDrone.stream_url || "";
        if (fieldHomeLng) fieldHomeLng.value = selectedDrone.home_longitude ?? "";
        if (fieldHomeLat) fieldHomeLat.value = selectedDrone.home_latitude ?? "";
        if (fieldBattery) fieldBattery.value = selectedDrone.battery_pct ?? "";
      } else {
        if (fieldInternalId) fieldInternalId.value = "";
        if (fieldDroneId) fieldDroneId.value = "";
        if (fieldName) fieldName.value = "";
        if (fieldStatus) fieldStatus.value = "offline";
        if (fieldRegion) fieldRegion.value = "";
        if (fieldPilot) fieldPilot.value = "";
        if (fieldStream) fieldStream.value = "";
        if (fieldHomeLng) fieldHomeLng.value = "";
        if (fieldHomeLat) fieldHomeLat.value = "";
        if (fieldBattery) fieldBattery.value = "";
      }
      modalEl.classList.remove("hidden");
    };

    const closeModal = () => {
      if (!modalEl || !formEl) return;
      modalEl.classList.add("hidden");
      setFormError("");
      formEl.reset();
      formEl.dataset.mode = "create";
      if (fieldInternalId) fieldInternalId.value = "";
    };

    const readFormPayload = () => {
      const drone_id = String(fieldDroneId?.value || "").trim();
      const name = String(fieldName?.value || "").trim();
      if (!drone_id || !name) {
        throw new Error("无人机编号和名称不能为空");
      }
      const home_longitude_raw = String(fieldHomeLng?.value || "").trim();
      const home_latitude_raw = String(fieldHomeLat?.value || "").trim();
      const battery_raw = String(fieldBattery?.value || "").trim();
      const home_longitude = home_longitude_raw ? toNumber(home_longitude_raw) : null;
      const home_latitude = home_latitude_raw ? toNumber(home_latitude_raw) : null;
      const battery_pct = battery_raw ? toNumber(battery_raw) : null;
      if (home_longitude_raw && home_longitude === null) {
        throw new Error("Home 经度格式错误");
      }
      if (home_latitude_raw && home_latitude === null) {
        throw new Error("Home 纬度格式错误");
      }
      if (battery_raw && battery_pct === null) {
        throw new Error("电量格式错误");
      }
      return {
        drone_id,
        name,
        status: String(fieldStatus?.value || "offline"),
        region_id: fieldRegion?.value ? Number(fieldRegion.value) : null,
        pilot_name: String(fieldPilot?.value || "").trim(),
        stream_url: String(fieldStream?.value || "").trim(),
        home_longitude,
        home_latitude,
        battery_pct,
      };
    };

    const deleteSelectedDrone = async () => {
      if (!selectedDrone || !selectedDrone.id) {
        alert("请先选择无人机");
        return;
      }
      if (!window.confirm(`确认删除无人机「${selectedDrone.name || selectedDrone.drone_id}」？`)) {
        return;
      }
      try {
        const response = await fetch(`/api/drone/devices/${selectedDrone.id}/`, {
          method: "DELETE",
          headers: { "X-Requested-With": "XMLHttpRequest" },
          credentials: "same-origin",
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
          throw new Error(data?.error || `删除失败(${response.status})`);
        }
        await loadDrones();
      } catch (error) {
        console.error(error);
        alert(`删除失败：${error.message || "unknown error"}`);
      }
    };

    if (deviceSelectEl) {
      deviceSelectEl.onchange = () => {
        setSelectedDrone(deviceSelectEl.value, { forceCenter: true }).catch(console.error);
      };
    }

    if (refreshBtn) {
      refreshBtn.onclick = async () => {
        await fetchAndRenderTelemetry(true);
        await fetchLinkedAlerts();
      };
    }

    if (simulateBtn) {
      simulateBtn.onclick = async () => {
        if (!selectedDrone || !selectedDrone.drone_id) {
          alert("请先选择无人机设备");
          return;
        }
        try {
          simulateBtn.disabled = true;
          await postJson("/api/drone/simulate/", {
            drone_id: selectedDrone.drone_id,
            steps: 40,
            radius_m: 320,
            step_seconds: 2,
          });
          playbackMode = false;
          playbackRunning = false;
          clearPlaybackTimer();
          setPlaybackButtonText();
          await fetchAndRenderTelemetry(true);
          await fetchLinkedAlerts();
        } catch (error) {
          console.error(error);
          alert("模拟轨迹生成失败，请稍后再试");
        } finally {
          simulateBtn.disabled = false;
        }
      };
    }

    if (sceneApplyBtn) {
      sceneApplyBtn.onclick = () => {
        applyDemoScenario().catch(console.error);
      };
    }

    if (waypointToggleBtn) {
      waypointToggleBtn.onclick = () => {
        if (!selectedDrone) {
          alert("请先选择无人机设备");
          return;
        }
        isWaypointMode = !isWaypointMode;
        if (isWaypointMode) {
          isNoFlyMode = false;
          noFlyDraftPoints = [];
          renderNoFlyDraft();
          setMapTip("航点模式已开启：点击地图添加航点");
        } else {
          setMapTip("航点模式已关闭");
        }
        toggleConsoleBtn(waypointToggleBtn, isWaypointMode);
        toggleConsoleBtn(noFlyToggleBtn, isNoFlyMode);
      };
    }

    if (waypointClearBtn) {
      waypointClearBtn.onclick = () => {
        missionWaypoints = [];
        renderMissionWaypoints();
        setMapTip("航点已清空");
      };
    }

    if (waypointSaveBtn) {
      waypointSaveBtn.onclick = async () => {
        await saveDroneMission();
      };
    }

    if (noFlyToggleBtn) {
      noFlyToggleBtn.onclick = () => {
        if (!selectedDrone) {
          alert("请先选择无人机设备");
          return;
        }
        isNoFlyMode = !isNoFlyMode;
        if (isNoFlyMode) {
          isWaypointMode = false;
          noFlyDraftPoints = [];
          renderNoFlyDraft();
          setMapTip("禁飞区绘制模式：点击地图逐点绘制，完成后点击“完成禁飞区”");
        } else {
          noFlyDraftPoints = [];
          renderNoFlyDraft();
          setMapTip("禁飞区绘制模式已关闭");
        }
        toggleConsoleBtn(noFlyToggleBtn, isNoFlyMode);
        toggleConsoleBtn(waypointToggleBtn, isWaypointMode);
      };
    }

    if (noFlyFinishBtn) {
      noFlyFinishBtn.onclick = () => {
        if (noFlyDraftPoints.length < 3) {
          alert("至少需要 3 个点才能形成禁飞区");
          return;
        }
        const nextName = `禁飞区${noFlyZones.length + 1}`;
        noFlyZones.push({
          name: nextName,
          points: noFlyDraftPoints.map((p) => ({ latitude: p.latitude, longitude: p.longitude })),
        });
        noFlyDraftPoints = [];
        renderNoFlyDraft();
        renderNoFlyZones();
        setMapTip(`${nextName} 已创建`);
      };
    }

    if (noFlyClearBtn) {
      noFlyClearBtn.onclick = () => {
        noFlyZones = [];
        noFlyDraftPoints = [];
        renderNoFlyDraft();
        renderNoFlyZones();
        setMapTip("禁飞区已清空");
      };
    }

    if (noFlySaveBtn) {
      noFlySaveBtn.onclick = async () => {
        await saveNoFlyZones();
      };
    }

    if (rtlBtn) {
      rtlBtn.onclick = async () => {
        if (!selectedDrone?.drone_id) {
          alert("请先选择无人机设备");
          return;
        }
        try {
          rtlBtn.disabled = true;
          const payload = await postJson("/api/drone/command/rtl/", {
            drone_id: selectedDrone.drone_id,
            reason: "manual_console",
          });
          const rtl = payload?.rtl || {};
          const commandState = payload?.command_state || null;
          const commandHistory = Array.isArray(payload?.command_history) ? payload.command_history : null;
          if (commandState) {
            selectedDrone = {
              ...selectedDrone,
              command_state: commandState,
              command_history: commandHistory || selectedDrone.command_history || [],
            };
            renderCommandState(commandState);
            renderCommandHistory(selectedDrone.command_history || []);
          }
          showAlertBanner(`返航命令已下发：${selectedDrone.name || selectedDrone.drone_id}`, 2);
          setMapTip(`返航命令时间：${formatTimeLocal(rtl.last_rtl_at)}`);
        } catch (error) {
          console.error(error);
          alert(`返航命令失败：${error?.data?.error || error.message || "unknown error"}`);
        } finally {
          rtlBtn.disabled = false;
        }
      };
    }

    if (commandRetryBtn) {
      commandRetryBtn.onclick = async () => {
        if (!selectedDrone?.drone_id) {
          alert("请先选择无人机设备");
          return;
        }
        const current = commandStateCache || {};
        const status = String(current.status || "").toLowerCase();
        const commandType = String(current.command_type || "").toLowerCase();
        if (!(status === "failed" && commandType === "rtl")) {
          alert("当前没有可重试的失败 RTL 指令");
          return;
        }
        try {
          commandRetryBtn.disabled = true;
          const commandId = String(current.command_id || "").trim();
          const payload = await postJson("/api/drone/command/rtl/", {
            drone_id: selectedDrone.drone_id,
            reason: commandId ? `retry:${commandId}` : "retry",
          });
          const commandState = payload?.command_state || null;
          const commandHistory = Array.isArray(payload?.command_history) ? payload.command_history : [];
          selectedDrone = {
            ...selectedDrone,
            command_state: commandState,
            command_history: commandHistory,
          };
          renderCommandState(commandState);
          renderCommandHistory(commandHistory);
          showAlertBanner(`重试命令已下发：${selectedDrone.name || selectedDrone.drone_id}`, 2);
        } catch (error) {
          console.error(error);
          alert(`重试失败：${error?.data?.error || error.message || "unknown error"}`);
        } finally {
          const keepDisabled =
            !(commandStateCache && String(commandStateCache.status || "").toLowerCase() === "failed" && String(commandStateCache.command_type || "").toLowerCase() === "rtl");
          commandRetryBtn.disabled = keepDisabled;
        }
      };
    }

    if (playbackToggleBtn) {
      playbackToggleBtn.onclick = () => {
        if (!telemetryRows.length) {
          alert("暂无轨迹数据，无法回放");
          return;
        }
        if (!playbackMode) {
          playbackIndex = 0;
          enterPlayback(true);
          return;
        }
        if (playbackRunning) {
          playbackRunning = false;
          clearPlaybackTimer();
          setPlaybackButtonText();
          return;
        }
        playbackRunning = true;
        enterPlayback(true);
      };
    }

    if (playbackLiveBtn) {
      playbackLiveBtn.onclick = () => {
        exitPlaybackToLive(true);
      };
    }

    if (playbackSlider) {
      playbackSlider.oninput = () => {
        if (!telemetryRows.length) return;
        if (!playbackMode) {
          playbackMode = true;
          playbackRunning = false;
          clearPlaybackTimer();
          setPlaybackButtonText();
        }
        setPlaybackIndex(Number(playbackSlider.value || "0"));
      };
    }

    if (playbackSpeedEl) {
      const cachedSpeed = Number(localStorage.getItem("dronePlaybackSpeed") || "1");
      const speedValue = [0.5, 1, 2, 4].includes(cachedSpeed) ? cachedSpeed : 1;
      playbackSpeed = speedValue;
      playbackSpeedEl.value = String(speedValue);
      playbackSpeedEl.onchange = () => {
        const next = Number(playbackSpeedEl.value || "1");
        playbackSpeed = [0.5, 1, 2, 4].includes(next) ? next : 1;
        localStorage.setItem("dronePlaybackSpeed", String(playbackSpeed));
        if (playbackMode && playbackRunning) {
          startPlaybackLoop();
        }
      };
    }

    if (alertRefreshBtn) {
      alertRefreshBtn.onclick = () => {
        fetchLinkedAlerts({ source: "manual" }).catch(console.error);
      };
    }

    if (alertRadiusEl) {
      alertRadiusEl.onchange = () => {
        alertKnownIds = new Set();
        fetchLinkedAlerts({ source: "radius-change" }).catch(console.error);
      };
    }

    if (alertRefreshIntervalEl) {
      alertRefreshIntervalEl.onchange = () => {
        const next = Number(alertRefreshIntervalEl.value || "5000");
        alertRefreshMs = alertRefreshChoices.has(next) ? next : 5000;
        localStorage.setItem("droneAlertRefreshMs", String(alertRefreshMs));
        resetAlertAutoRefreshTimer();
      };
    }

    if (alertConfigSaveBtn) {
      alertConfigSaveBtn.onclick = () => {
        saveDroneAlertConfig().catch(console.error);
      };
    }

    if (alertConfigResetBtn) {
      alertConfigResetBtn.onclick = () => {
        resetDroneAlertConfigForm();
      };
    }

    if (alertSelectAllEl) {
      alertSelectAllEl.onchange = () => {
        const checked = !!alertSelectAllEl.checked;
        if (checked) {
          alertVisibleIds.forEach((eventId) => alertSelectedIds.add(normalizeAlertId(eventId)));
        } else {
          alertVisibleIds.forEach((eventId) => alertSelectedIds.delete(normalizeAlertId(eventId)));
        }
        rerenderAlerts();
      };
    }

    if (alertBatchConfirmBtn) {
      alertBatchConfirmBtn.onclick = () => {
        applyAlertBatchAction("confirm").catch(console.error);
      };
    }

    if (alertBatchFalseBtn) {
      alertBatchFalseBtn.onclick = () => {
        applyAlertBatchAction("false_alarm").catch(console.error);
      };
    }

    if (alertBatchDeleteBtn) {
      alertBatchDeleteBtn.onclick = () => {
        applyAlertBatchAction("delete").catch(console.error);
      };
    }

    if (alertListEl) {
      alertListEl.onclick = (event) => {
        const groupToggleBtn = event.target.closest(".js-drone-alert-group-toggle");
        if (groupToggleBtn) {
          event.preventDefault();
          const groupKey = normalizeAlertId(groupToggleBtn.dataset.groupKey);
          if (groupKey) {
            alertGroupCollapsed[groupKey] = !alertGroupCollapsed[groupKey];
            rerenderAlerts();
          }
          return;
        }
        const checkEl = event.target.closest(".js-drone-alert-check");
        if (checkEl) {
          const eventId = normalizeAlertId(checkEl.dataset.eventId);
          if (!eventId) return;
          if (checkEl.checked) {
            alertSelectedIds.add(eventId);
          } else {
            alertSelectedIds.delete(eventId);
          }
          updateAlertSelectionUi();
          return;
        }
        const focusBtn = event.target.closest(".js-drone-alert-focus");
        const openBtn = event.target.closest(".js-drone-alert-open");
        const row = event.target.closest(".drone-alert-item");
        const eventId = focusBtn?.dataset?.eventId || row?.dataset?.eventId;
        if (openBtn?.href) {
          event.preventDefault();
          window.open(openBtn.href, "_blank", "noopener");
          return;
        }
        if (!eventId) return;
        if (focusBtn) {
          event.preventDefault();
        }
        highlightAlertOnMap(eventId);
      };
    }

    if (addBtn) addBtn.onclick = () => openModal("create");
    if (editBtn) editBtn.onclick = () => openModal("edit");
    if (deleteBtn) {
      deleteBtn.onclick = () => {
        deleteSelectedDrone().catch(console.error);
      };
    }

    if (modalCloseBtn) modalCloseBtn.onclick = closeModal;
    if (formCancelBtn) formCancelBtn.onclick = closeModal;
    if (modalEl) {
      modalEl.onclick = (event) => {
        if (event.target === modalEl) {
          closeModal();
        }
      };
    }

    if (formEl) {
      formEl.onsubmit = async (event) => {
        event.preventDefault();
        const mode = formEl.dataset.mode || "create";
        let payload = null;
        try {
          payload = readFormPayload();
        } catch (error) {
          setFormError(error.message || "表单校验失败");
          return;
        }
        try {
          setFormError("");
          if (formSubmitBtn) formSubmitBtn.disabled = true;
          if (mode === "edit") {
            const internalId = Number(fieldInternalId?.value || selectedDrone?.id || 0);
            if (!internalId) {
              throw new Error("未找到设备 ID，无法编辑");
            }
            const result = await putJson(`/api/drone/devices/${internalId}/`, payload);
            closeModal();
            await loadDrones(result?.item?.drone_id || payload.drone_id);
          } else {
            const result = await postJson("/api/drone/devices/", payload);
            closeModal();
            await loadDrones(result?.drone_id || payload.drone_id);
          }
        } catch (error) {
          console.error(error);
          setFormError(error?.data?.error || error.message || "保存失败");
        } finally {
          if (formSubmitBtn) formSubmitBtn.disabled = false;
        }
      };
    }

    updateAlertSelectionUi();
    await loadRegions();
    await loadDroneAlertConfig();
    await loadDrones();
    setPlaybackButtonText();
    updateStreamStats();
    resetAlertAutoRefreshTimer();

    droneStreamStatsTimer = setInterval(() => {
      if (document.hidden) return;
      updateStreamStats();
    }, 1000);

    droneVideoAiTimer = setInterval(() => {
      if (document.hidden || !selectedDrone) return;
      runVideoAiProbe().catch(console.error);
    }, 2000);

    droneTelemetryTimer = setInterval(() => {
      if (document.hidden || !selectedDrone || playbackMode) return;
      ensureLiveChannel();
      const wsReady =
        !!droneLiveSocket &&
        (droneLiveSocket.readyState === window.WebSocket.OPEN ||
          droneLiveSocket.readyState === window.WebSocket.CONNECTING);
      const sseReady =
        !!droneLiveEventSource &&
        (droneLiveEventSource.readyState === 0 || droneLiveEventSource.readyState === 1);
      if (wsReady || sseReady) return;
      fetchAndRenderTelemetry(false).catch(console.error);
    }, 5000);
  };

  const renderGIS = async () => {
    const mapEl = document.getElementById("map");
    if (!mapEl) {
      return;
    }

    const renderMapNotice = (title, detail) => {
      mapEl.innerHTML = `
        <div class="map-empty-state">
          <div class="map-empty-title">${escapeHtml(title)}</div>
          <div class="map-empty-desc" data-map-fail-desc>${escapeHtml(detail)}</div>
          <div class="map-empty-hint" data-map-fail-hint>请检查 .env / 系统配置后刷新页面</div>
        </div>
      `;
    };

    const GIS_PUBLIC_IP_STORAGE_KEY = "gis_public_ip_last_v1";
    const normalizePublicIpText = (value) => {
      const text = String(value || "").trim();
      if (!text || text === "--") return "";
      return text;
    };
    const readLocalText = (key) => {
      try {
        return String(window.localStorage.getItem(key) || "").trim();
      } catch (error) {
        return "";
      }
    };
    const writeLocalText = (key, value) => {
      const text = String(value || "").trim();
      if (!text) return;
      try {
        window.localStorage.setItem(key, text);
      } catch (error) {
        // ignore storage failures
      }
    };

    const amapKey = (mapEl.dataset.amapKey || "").trim();
    const amapSecurityJsCode = (mapEl.dataset.amapSecurityJsCode || "").trim();
    const forceFallback = String(mapEl.dataset.forceFallback || "").trim() === "1";
    const initMapFailDiagnostics = () => {
      const panel = document.getElementById("gis-search-diagnostics");
      const jsKeyEl = document.getElementById("gis-diag-js-key");
      const webKeyEl = document.getElementById("gis-diag-web-key");
      const errorCodeEl = document.getElementById("gis-diag-error-code");
      const latencyEl = document.getElementById("gis-diag-latency");
      const publicIpEl = document.getElementById("gis-diag-public-ip");
      const runBtn = document.getElementById("gis-diag-run-btn");
      const copyBtn = document.getElementById("gis-diag-copy-ip-btn");
      const messageEl = document.getElementById("gis-diag-message");
      const toggleBtn = document.getElementById("gis-diag-toggle-btn");
      let currentPublicIp = "--";

      const setText = (el, value) => {
        if (!el) return;
        const text = String(value || "").trim();
        el.textContent = text || "--";
      };
      const maskKey = (value) => {
        const text = String(value || "").trim();
        if (!text || text.startsWith("YOUR_")) return "--";
        if (text.length <= 8) return text;
        return `${text.slice(0, 4)}...${text.slice(-4)}`;
      };
      const setDiagnosticsOpen = (isOpen) => {
        if (!panel || !toggleBtn) return;
        panel.classList.toggle("is-collapsed", !isOpen);
        toggleBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
        toggleBtn.textContent = isOpen ? "收起诊断" : "搜索诊断";
      };
      const setMessage = (value) => {
        if (!messageEl) return;
        const text = String(value || "").trim();
        messageEl.textContent = text || "点击校验后会显示高德链路状态";
      };
      const update = (patch = {}) => {
        if (Object.prototype.hasOwnProperty.call(patch, "amapJsKeyMasked")) {
          setText(jsKeyEl, patch.amapJsKeyMasked || "--");
        }
        if (Object.prototype.hasOwnProperty.call(patch, "amapWebKeyMasked")) {
          setText(webKeyEl, patch.amapWebKeyMasked || "--");
        }
        if (Object.prototype.hasOwnProperty.call(patch, "lastErrorCode")) {
          setText(errorCodeEl, patch.lastErrorCode || "--");
          if (String(patch.lastErrorCode || "").trim() && String(patch.lastErrorCode || "").trim() !== "--") {
            setDiagnosticsOpen(true);
          }
        }
        if (Object.prototype.hasOwnProperty.call(patch, "latencyMs")) {
          const latency = patch.latencyMs;
          if (typeof latency === "number" && Number.isFinite(latency)) {
            setText(latencyEl, `${Math.max(0, Math.round(latency))} ms`);
          } else {
            setText(latencyEl, latency || "--");
          }
        }
        if (Object.prototype.hasOwnProperty.call(patch, "publicIp")) {
          currentPublicIp = patch.publicIp || "--";
          setText(publicIpEl, currentPublicIp);
        }
        if (Object.prototype.hasOwnProperty.call(patch, "message")) {
          setMessage(patch.message);
        }
      };
      const copyText = async (value) => {
        const text = String(value || "").trim();
        if (!text || text === "--") return false;
        if (navigator && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
          await navigator.clipboard.writeText(text);
          return true;
        }
        const textarea = document.createElement("textarea");
        textarea.value = text;
        textarea.setAttribute("readonly", "readonly");
        textarea.style.position = "fixed";
        textarea.style.top = "-9999px";
        document.body.appendChild(textarea);
        textarea.select();
        let ok = false;
        try {
          ok = document.execCommand("copy");
        } catch (error) {
          ok = false;
        } finally {
          document.body.removeChild(textarea);
        }
        return ok;
      };

      update({
        amapJsKeyMasked: (panel && panel.dataset && panel.dataset.jsKey) || maskKey(amapKey),
        amapWebKeyMasked: (panel && panel.dataset && panel.dataset.webKey) || "--",
        lastErrorCode: "--",
        latencyMs: "--",
        publicIp: "--",
        message: "",
      });

      const runDiagnostics = async (options = {}) => {
        const silent = !!(options && options.silent);
        if (runBtn && runBtn.dataset.loading === "1") return;
        if (runBtn) runBtn.dataset.loading = "1";
        if (!silent) {
          if (runBtn) {
            runBtn.disabled = true;
            runBtn.textContent = "诊断中...";
          }
          update({ message: "正在校验高德链路..." });
        }
        const startedAt =
          typeof window !== "undefined" && window.performance && typeof window.performance.now === "function"
            ? window.performance.now()
            : Date.now();
        try {
          const resp = await fetch("/api/gis/search-diagnose/", {
            method: "GET",
            headers: { Accept: "application/json" },
            credentials: "same-origin",
          });
          let payload = {};
          try {
            payload = await resp.json();
          } catch (error) {
            payload = {};
          }
          const fallbackLatencyRaw =
            typeof window !== "undefined" && window.performance && typeof window.performance.now === "function"
              ? window.performance.now() - startedAt
              : Date.now() - startedAt;
          const fallbackLatency = Math.max(0, Math.round(Number(fallbackLatencyRaw) || 0));
          const backendLatency = Number(payload && payload.latency_ms);
          const latencyMs = Number.isFinite(backendLatency) ? Math.max(0, Math.round(backendLatency)) : fallbackLatency;
          const errorCode = String(payload && payload.error_code ? payload.error_code : "").trim();
          const publicIp = normalizePublicIpText(payload && payload.public_ip ? payload.public_ip : "");
          const message = String(payload && payload.message ? payload.message : "").trim();
          update({
            amapJsKeyMasked: String(payload && payload.amap_js_key_masked ? payload.amap_js_key_masked : "").trim() || undefined,
            amapWebKeyMasked: String(payload && payload.amap_web_key_masked ? payload.amap_web_key_masked : "").trim() || undefined,
            lastErrorCode: errorCode || (resp.ok && payload.ok ? "--" : "DIAG_FAILED"),
            latencyMs,
            publicIp: publicIp || "--",
            message: message || (payload && payload.ok ? "高德检索链路正常" : "诊断失败"),
          });
          const mapFailDescEl = mapEl.querySelector("[data-map-fail-desc]");
          const mapFailHintEl = mapEl.querySelector("[data-map-fail-hint]");
          if (mapFailDescEl) {
            if (message) {
              mapFailDescEl.textContent = message;
            } else if (errorCode) {
              mapFailDescEl.textContent = `诊断错误码：${errorCode}`;
            }
          }
          if (mapFailHintEl && publicIp) {
            mapFailHintEl.textContent = `当前出口公网IP：${publicIp}`;
          }
          if (publicIp) {
            const previousIp = normalizePublicIpText(readLocalText(GIS_PUBLIC_IP_STORAGE_KEY));
            writeLocalText(GIS_PUBLIC_IP_STORAGE_KEY, publicIp);
            if (previousIp && previousIp !== publicIp) {
              const codeUpper = String(errorCode || "").trim().toUpperCase();
              const needWhitelist = ["10005", "INVALID_USER_IP", "USERKEY_PLAT_NOMATCH"].includes(codeUpper);
              update({
                publicIp,
                message: needWhitelist
                  ? `检测到出口IP变化：${previousIp} -> ${publicIp}。请到高德控制台更新白名单。`
                  : `检测到出口IP变化：${previousIp} -> ${publicIp}。`,
              });
              setDiagnosticsOpen(true);
            }
          }
        } catch (error) {
          const fallbackLatencyRaw =
            typeof window !== "undefined" && window.performance && typeof window.performance.now === "function"
              ? window.performance.now() - startedAt
              : Date.now() - startedAt;
          const fallbackLatency = Math.max(0, Math.round(Number(fallbackLatencyRaw) || 0));
          update({
            lastErrorCode: "DIAG_FETCH_ERROR",
            latencyMs: fallbackLatency,
            message: "诊断请求失败，请稍后重试",
          });
          const mapFailDescEl = mapEl.querySelector("[data-map-fail-desc]");
          if (mapFailDescEl) {
            mapFailDescEl.textContent = "诊断请求失败，请检查网络后重试";
          }
        } finally {
          if (runBtn) {
            runBtn.dataset.loading = "0";
            runBtn.disabled = false;
            runBtn.textContent = "一键校验";
          }
        }
      };

      if (runBtn && !runBtn.dataset.mapFailBound) {
        runBtn.dataset.mapFailBound = "1";
        runBtn.addEventListener("click", () => {
          runDiagnostics();
        });
      }
      if (copyBtn && !copyBtn.dataset.mapFailBound) {
        copyBtn.dataset.mapFailBound = "1";
        copyBtn.addEventListener("click", async () => {
          if (!normalizePublicIpText(currentPublicIp)) {
            setMessage("当前还没有公网 IP，请先点“一键校验”后再复制");
            return;
          }
          if (copyBtn.dataset.loading === "1") return;
          copyBtn.dataset.loading = "1";
          copyBtn.disabled = true;
          copyBtn.textContent = "复制中...";
          try {
            const ok = await copyText(currentPublicIp);
            setMessage(ok ? `已复制公网 IP：${currentPublicIp}` : "复制失败，请手动复制公网 IP");
          } catch (error) {
            setMessage("复制失败，请手动复制公网 IP");
          } finally {
            copyBtn.dataset.loading = "0";
            copyBtn.disabled = false;
            copyBtn.textContent = "复制公网IP";
          }
        });
      }
      void runDiagnostics({ silent: true });
    };

    const ensureLeafletRuntime = async () => {
      if (window.L && typeof window.L.map === "function") {
        return true;
      }

      const ensureCss = () =>
        new Promise((resolve) => {
          const href = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
          const existing = Array.from(document.querySelectorAll('link[rel="stylesheet"]')).find(
            (el) => String(el.getAttribute("href") || "").includes("leaflet")
          );
          if (existing) {
            resolve(true);
            return;
          }
          const link = document.createElement("link");
          link.rel = "stylesheet";
          link.href = href;
          link.crossOrigin = "";
          link.onload = () => resolve(true);
          link.onerror = () => resolve(false);
          document.head.appendChild(link);
        });

      const ensureScript = () =>
        new Promise((resolve) => {
          if (window.L && typeof window.L.map === "function") {
            resolve(true);
            return;
          }
          const src = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
          const existing = Array.from(document.querySelectorAll("script")).find((el) =>
            String(el.getAttribute("src") || "").includes("leaflet")
          );
          if (existing) {
            const waitStart = Date.now();
            const timer = window.setInterval(() => {
              if (window.L && typeof window.L.map === "function") {
                window.clearInterval(timer);
                resolve(true);
                return;
              }
              if (Date.now() - waitStart > 5000) {
                window.clearInterval(timer);
                resolve(false);
              }
            }, 120);
            return;
          }
          const script = document.createElement("script");
          script.src = src;
          script.async = true;
          script.onload = () => resolve(true);
          script.onerror = () => resolve(false);
          document.head.appendChild(script);
        });

      const cssOk = await ensureCss();
      const scriptOk = await ensureScript();
      return Boolean(cssOk && scriptOk && window.L && typeof window.L.map === "function");
    };

    const initLeafletFallback = async (title, detail) => {
      const ready = await ensureLeafletRuntime();
      if (!ready || !window.L || typeof window.L.map !== "function") {
        renderMapNotice(title || "GIS 加载失败", detail || "高德地图与备用底图均不可用");
        return false;
      }

      mapEl.innerHTML = "";
      mapEl.classList.add("gis-fallback-host");
      const canvas = document.createElement("div");
      canvas.className = "gis-fallback-map-canvas";
      mapEl.appendChild(canvas);

      const banner = document.createElement("div");
      banner.className = "gis-fallback-banner";
      const fallbackTitle = String(title || "").trim() || "高德地图不可用";
      const fallbackDetail = String(detail || "").trim() || "已切换备用底图模式";
      banner.innerHTML = `<strong>${escapeHtml(fallbackTitle)}</strong><span>${escapeHtml(fallbackDetail)}</span>`;
      console.warn("[GIS] Fallback:", fallbackTitle, fallbackDetail);
      mapEl.appendChild(banner);

      const controlsToggleBtn = document.getElementById("gis-controls-toggle");
      const controlsPanel = document.getElementById("gis-map-controls");
      if (controlsToggleBtn) controlsToggleBtn.style.display = "none";
      if (controlsPanel) controlsPanel.style.display = "none";

      const fallbackCenter = [39.90923, 116.397428];
      const fallbackMap = window.L.map(canvas, {
        zoomControl: true,
        minZoom: 3,
      }).setView(fallbackCenter, 5);

      const fallbackBaseLayer = createGaodeLeafletTileLayer();
      if (fallbackBaseLayer) {
        fallbackBaseLayer.addTo(fallbackMap);
      }

      const locationToast = document.getElementById("gis-location-toast");
      const showToast = (message, type = "success") => {
        if (!locationToast) return;
        const text = String(message || "").trim();
        if (!text) return;
        locationToast.textContent = text;
        locationToast.classList.remove("hidden");
        locationToast.classList.remove("is-error", "is-show");
        if (type === "error") {
          locationToast.classList.add("is-error");
        }
        window.requestAnimationFrame(() => {
          locationToast.classList.add("is-show");
        });
        window.setTimeout(() => {
          locationToast.classList.remove("is-show");
          window.setTimeout(() => {
            locationToast.classList.add("hidden");
          }, 220);
        }, 2200);
      };

      const layer = window.L.layerGroup().addTo(fallbackMap);
      const statusColor = (status) => {
        const key = String(status || "").trim().toLowerCase();
        if (key === "online") return "#2ec4b6";
        if (key === "fault") return "#ef476f";
        if (key === "stale") return "#ffd166";
        return "#94a3b8";
      };

      let fallbackItems = [];
      try {
        const payload = await apiFetch("/api/devices/");
        fallbackItems = Array.isArray(payload.items) ? payload.items : [];
      } catch (error) {
        fallbackItems = [];
      }

      const validPoints = [];
      layer.clearLayers();
      fallbackItems.forEach((item) => {
        const lng = Number(item && item.longitude);
        const lat = Number(item && item.latitude);
        if (!Number.isFinite(lng) || !Number.isFinite(lat)) return;
        const marker = window.L.circleMarker([lat, lng], {
          radius: 8,
          color: statusColor(item.status),
          fillColor: statusColor(item.status),
          fillOpacity: 0.85,
          weight: 2,
        });
        const statusText = statusLabels[item.status] || item.status || "--";
        marker.bindPopup(
          `
          <div class="gis-info">
            <div class="gis-info-title">${escapeHtml(item.name || item.device_id || "设备")}</div>
            <div class="gis-info-line"><strong>编号:</strong> ${escapeHtml(item.device_id || "--")}</div>
            <div class="gis-info-line"><strong>状态:</strong> ${escapeHtml(statusText)}</div>
            <div class="gis-info-line"><strong>辖区:</strong> ${escapeHtml(item.region__name || "--")}</div>
          </div>
          `
        );
        marker.addTo(layer);
        validPoints.push([lat, lng]);
      });

      if (validPoints.length) {
        try {
          fallbackMap.fitBounds(validPoints, {
            padding: [24, 24],
          });
        } catch (error) {
          fallbackMap.setView(fallbackCenter, 5);
        }
      } else {
        fallbackMap.setView(fallbackCenter, 5);
      }

      const searchInput = document.getElementById("gis-location-search-input");
      const searchBtn = document.getElementById("gis-location-search-btn");
      const locateDevice = () => {
        const keyword = String(searchInput && searchInput.value ? searchInput.value : "")
          .trim()
          .toUpperCase();
        if (!keyword) {
          showToast("请输入设备编号，如 CAM-001", "error");
          return;
        }
        const target =
          fallbackItems.find((item) => String(item.device_id || "").trim().toUpperCase() === keyword) ||
          fallbackItems.find((item) =>
            String(item.name || "")
              .trim()
              .toUpperCase()
              .includes(keyword)
          );
        if (!target) {
          showToast(`未找到设备编号：${keyword}`, "error");
          return;
        }
        const lng = Number(target.longitude);
        const lat = Number(target.latitude);
        if (!Number.isFinite(lng) || !Number.isFinite(lat)) {
          showToast(`设备 ${keyword} 缺少坐标，无法定位`, "error");
          return;
        }
        fallbackMap.setView([lat, lng], 16, { animate: true });
        showToast(`已定位设备：${target.device_id || keyword}`, "success");
      };
      if (searchBtn && !searchBtn.dataset.fallbackBound) {
        searchBtn.dataset.fallbackBound = "1";
        searchBtn.addEventListener("click", locateDevice);
      }
      if (searchInput && !searchInput.dataset.fallbackBound) {
        searchInput.dataset.fallbackBound = "1";
        searchInput.addEventListener("keydown", (event) => {
          if (event.key !== "Enter") return;
          event.preventDefault();
          locateDevice();
        });
      }

      return true;
    };

    if (forceFallback) {
      const fallbackReady = await initLeafletFallback(
        "GIS 兼容底图模式",
        "已启用强制备用底图（MAP_FORCE_FALLBACK=1）"
      );
      if (!fallbackReady) {
        initMapFailDiagnostics();
      }
      return;
    }

    if (!amapKey || amapKey === "YOUR_AMAP_KEY") {
      const fallbackReady = await initLeafletFallback(
        "GIS 备用底图模式",
        "未检测到有效 AMap Key（AMAP_KEY）"
      );
      if (!fallbackReady) {
        initMapFailDiagnostics();
      }
      return;
    }

    let amapReady = false;
    try {
      amapReady = await ensureAmapRuntime({
        amapKey,
        amapSecurityJsCode,
        plugins: ["AMap.AutoComplete", "AMap.Geocoder", "AMap.PlaceSearch", "AMap.DistrictSearch"],
      });
    } catch (error) {
      console.error(error);
      amapReady = false;
    }
    if (!amapReady) {
      const currentHost = String(window.location.host || "").trim() || "unknown-host";
      const fallbackReady = await initLeafletFallback(
        "GIS 备用底图模式",
        `高德地图脚本加载失败（当前域名：${currentHost}），已切换备用底图`
      );
      initMapFailDiagnostics();
      if (!fallbackReady) {
        renderMapNotice("GIS 加载失败", "高德地图脚本加载失败，请检查网络或 Key 白名单");
      }
      return;
    }

    mapEl.classList.remove("gis-fallback-host");
    mapEl.innerHTML = "";
    const controlsToggleBtnInit = document.getElementById("gis-controls-toggle");
    const controlsPanelInit = document.getElementById("gis-map-controls");
    if (controlsToggleBtnInit) controlsToggleBtnInit.style.display = "";
    if (controlsPanelInit) controlsPanelInit.style.display = "";
    const DEFAULT_CENTER = [116.397428, 39.90923];
    let items = [];
    let deviceById = new Map();
    let regionItems = [];
    let policeItems = [];

    let map = null;
    try {
      map = new window.AMap.Map("map", {
        zoom: 13,
        center: DEFAULT_CENTER,
        lang: "zh_cn",
        viewMode: "2D",
        jogEnable: false,
        animateEnable: false,
        resizeEnable: true,
      });
    } catch (error) {
      console.error(error);
      const fallbackReady = await initLeafletFallback(
        "GIS 备用底图模式",
        "高德地图初始化失败，已切换备用底图"
      );
      initMapFailDiagnostics();
      if (!fallbackReady) {
        renderMapNotice("GIS 加载失败", "高德地图初始化失败，请检查 Key、白名单或网络设置");
      }
      return;
    }

    const gisMapDomReady = await waitForAmapDomReady(mapEl);
    if (!gisMapDomReady) {
      try {
        if (map && typeof map.destroy === "function") {
          map.destroy();
        }
      } catch (destroyError) {
        console.warn(destroyError);
      }
      const currentHost = String(window.location.host || "").trim() || "unknown-host";
      const fallbackReady = await initLeafletFallback(
        "GIS 备用底图模式",
        `高德底图未返回（当前域名：${currentHost}），已切换备用底图`
      );
      initMapFailDiagnostics();
      if (!fallbackReady) {
        renderMapNotice("GIS 加载失败", "高德底图未返回，请检查 JS Key 域名白名单");
      }
      return;
    }

    const shouldFallbackByAmapRuntimeError = async () => {
      const checkText = () =>
        String(mapEl.textContent || "")
          .replace(/\s+/g, "")
          .toUpperCase();
      const failKeywords = [
        "GIS加载失败",
        "高德白名单",
        "当前服务器出口IP",
        "WEBSERVICEKEY",
        "INVALID_USER_IP",
        "USERKEY_PLAT_NOMATCH",
        "10005",
      ];
      const wait = (ms) =>
        new Promise((resolve) => {
          window.setTimeout(resolve, ms);
        });
      for (const delayMs of [260, 720, 1200]) {
        await wait(delayMs);
        const text = checkText();
        if (!text) continue;
        if (!failKeywords.some((keyword) => text.includes(keyword))) continue;
        try {
          if (map && typeof map.destroy === "function") {
            map.destroy();
          }
        } catch (destroyError) {
          console.warn(destroyError);
        }
        const fallbackReady = await initLeafletFallback(
          "GIS 备用底图模式",
          "高德鉴权失败（白名单/平台限制），已切换备用底图"
        );
        initMapFailDiagnostics();
        if (!fallbackReady) {
          renderMapNotice("GIS 加载失败", "高德鉴权失败，且备用底图加载失败");
        }
        return true;
      }
      return false;
    };

    if (await shouldFallbackByAmapRuntimeError()) {
      return;
    }

    const infoWindow = new window.AMap.InfoWindow({
      offset: new window.AMap.Pixel(0, -20),
      autoMove: false,
    });

    const baseLayer = new window.AMap.TileLayer();
    const trafficLayer = new window.AMap.TileLayer.Traffic({ zIndex: 10 });
    const satelliteLayer = new window.AMap.TileLayer.Satellite();
    const roadNetLayer = new window.AMap.TileLayer.RoadNet();

    const markers = [];
    const markerByDeviceId = new Map();
    const alertCircles = [];
    const alertTexts = [];
    const alertOverlayByKey = new Map();
    let latestAlertData = null;
    let alertLoadDebounceTimer = null;
    let alertFetchAbortController = null;
    let alertFetchSeq = 0;
    let alertAppliedSeq = 0;
    const alertPayloadCache = new Map();
    const ALERT_DEBOUNCE_MS = 180;
    const ALERT_PAYLOAD_TTL_MS = 3000;

    const toggleTraffic = document.getElementById("gis-toggle-traffic");
    const toggleSatellite = document.getElementById("gis-toggle-satellite");
    const togglePlace = document.getElementById("gis-toggle-place");
    const toggleBoundary = document.getElementById("gis-toggle-boundary");
    const toggleLabels = document.getElementById("gis-toggle-labels");
    const toggleAlerts = document.getElementById("gis-toggle-alerts");
    const statusFilter = document.getElementById("gis-filter-status");
    const regionFilter = document.getElementById("gis-filter-region");
    const policeFilter = document.getElementById("gis-filter-police");
    const scopeFilter = document.getElementById("gis-filter-scope");
    const levelFilter = document.getElementById("gis-filter-level");
    const windowFilter = document.getElementById("gis-filter-window");
    const alertSummary = document.getElementById("gis-alert-summary");
    const refreshAlertsBtn = document.getElementById("gis-refresh-alerts");
    const fitBtn = document.getElementById("gis-fit");
    const controlsPanel = document.getElementById("gis-map-controls");
    const controlsToggleBtn = document.getElementById("gis-controls-toggle");
    const searchPanel = document.querySelector(".gis-search-panel");
    const searchInput = document.getElementById("gis-location-search-input");
    const searchBtn = document.getElementById("gis-location-search-btn");
    const searchSuggestions = document.getElementById("gis-location-suggestions");
    const searchMemory = document.getElementById("gis-search-memory");
    const favoriteListEl = document.getElementById("gis-favorite-list");
    const recentListEl = document.getElementById("gis-recent-list");
    const recentClearBtn = document.getElementById("gis-recent-clear-btn");
    const locationToast = document.getElementById("gis-location-toast");
    const diagnosticsPanel = document.getElementById("gis-search-diagnostics");
    const diagJsKeyEl = document.getElementById("gis-diag-js-key");
    const diagWebKeyEl = document.getElementById("gis-diag-web-key");
    const diagErrorCodeEl = document.getElementById("gis-diag-error-code");
    const diagLatencyEl = document.getElementById("gis-diag-latency");
    const diagPublicIpEl = document.getElementById("gis-diag-public-ip");
    const diagRunBtn = document.getElementById("gis-diag-run-btn");
    const diagCopyIpBtn = document.getElementById("gis-diag-copy-ip-btn");
    const diagMessageEl = document.getElementById("gis-diag-message");
    const diagToggleBtn = document.getElementById("gis-diag-toggle-btn");

    let autoCompleteService = null;
    let geocoderService = null;
    let placeSearchServiceGlobal = null;
    let placeSearchServiceCityHint = null;
    let districtSearchService = null;
    let searchPluginReady = null;
    let suggestionSeq = 0;
    let suggestionTips = [];
    let searchDebounceTimer = null;
    let searchMarker = null;
    let searchBoundaryPolygons = [];
    let activeSuggestionIndex = -1;
    let markerAnimTimer = null;
    let toastHideTimer = null;
    let locateRequestSeq = 0;
    let diagAutoRunning = false;
    let diagAutoLastAt = 0;
    const SEARCH_PLUGIN_TIMEOUT_MS = 5000;
    const SEARCH_REQUEST_TIMEOUT_MS = 4200;
    const BACKEND_SEARCH_TIMEOUT_MS = 2200;
    const BACKEND_INDEX_TIMEOUT_MS = 15000;
    const BACKEND_SUGGESTION_PAGE_SIZE = 25;
    const MAX_SUGGESTION_COUNT = 80;
    const NATIONAL_HINTS_READY_COUNT = 30000;
    const RECENT_PLACES_STORAGE_KEY = "gis_recent_places_v1";
    const FAVORITE_PLACES_STORAGE_KEY = "gis_favorite_places_v1";
    const MAX_RECENT_PLACE_COUNT = 8;
    const MAX_FAVORITE_PLACE_COUNT = 20;
    let recentPlaces = [];
    let favoritePlaces = [];
    let favoritePlaceKeySet = new Set();
    const suggestionPager = {
      keyword: "",
      page: 0,
      limit: BACKEND_SUGGESTION_PAGE_SIZE,
      hasMore: false,
      loadingMore: false,
    };

    const maskKey = (value) => {
      const text = String(value || "").trim();
      if (!text || text.startsWith("YOUR_")) return "--";
      if (text.length <= 8) return text;
      return `${text.slice(0, 4)}...${text.slice(-4)}`;
    };

    const diagState = {
      amapJsKeyMasked: "--",
      amapWebKeyMasked: "--",
      lastErrorCode: "--",
      latencyMs: "--",
      publicIp: "--",
      message: "",
    };

    const setText = (el, value) => {
      if (!el) return;
      const text = String(value || "").trim();
      el.textContent = text || "--";
    };

    const renderDiagnostics = () => {
      setText(diagJsKeyEl, diagState.amapJsKeyMasked);
      setText(diagWebKeyEl, diagState.amapWebKeyMasked);
      setText(diagErrorCodeEl, diagState.lastErrorCode);
      setText(diagPublicIpEl, diagState.publicIp);
      if (diagMessageEl) {
        diagMessageEl.textContent = String(diagState.message || "点击校验后会显示高德链路状态");
      }
      if (typeof diagState.latencyMs === "number" && Number.isFinite(diagState.latencyMs)) {
        setText(diagLatencyEl, `${Math.max(0, Math.round(diagState.latencyMs))} ms`);
      } else {
        setText(diagLatencyEl, diagState.latencyMs);
      }
    };

    const setDiagnosticsOpen = (isOpen) => {
      if (!diagnosticsPanel || !diagToggleBtn) return;
      diagnosticsPanel.classList.toggle("is-collapsed", !isOpen);
      diagToggleBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
      diagToggleBtn.textContent = isOpen ? "收起诊断" : "搜索诊断";
    };

    const updateDiagnostics = (patch) => {
      if (!patch || typeof patch !== "object") return;
      diagState.amapJsKeyMasked = patch.amapJsKeyMasked || diagState.amapJsKeyMasked;
      diagState.amapWebKeyMasked = patch.amapWebKeyMasked || diagState.amapWebKeyMasked;
      if (Object.prototype.hasOwnProperty.call(patch, "lastErrorCode")) {
        diagState.lastErrorCode = patch.lastErrorCode || "--";
      }
      if (Object.prototype.hasOwnProperty.call(patch, "latencyMs")) {
        diagState.latencyMs = patch.latencyMs;
      }
      if (Object.prototype.hasOwnProperty.call(patch, "publicIp")) {
        diagState.publicIp = patch.publicIp || "--";
      }
      if (Object.prototype.hasOwnProperty.call(patch, "message")) {
        diagState.message = String(patch.message || "").trim();
      }
      renderDiagnostics();
      const latestCode = String(diagState.lastErrorCode || "").trim();
      if (latestCode && latestCode !== "--") {
        setDiagnosticsOpen(true);
      }
    };

    updateDiagnostics({
      amapJsKeyMasked:
        (diagnosticsPanel && diagnosticsPanel.dataset && diagnosticsPanel.dataset.jsKey) ||
        maskKey(amapKey),
      amapWebKeyMasked:
        (diagnosticsPanel && diagnosticsPanel.dataset && diagnosticsPanel.dataset.webKey) || "--",
      lastErrorCode: "--",
      latencyMs: "--",
      publicIp: "--",
      message: "",
    });

    const windowLabelMap = {
      "1h": "最近 1 小时",
      "6h": "最近 6 小时",
      "24h": "最近 24 小时",
      "7d": "最近 7 天",
      "30d": "最近 30 天",
    };

    const LOCAL_GEO_HINTS = [
      { name: "北京市", district: "华北", address: "直辖市", location: [116.407526, 39.90403], source: "local" },
      { name: "天津市", district: "华北", address: "直辖市", location: [117.200983, 39.084158], source: "local" },
      { name: "上海市", district: "华东", address: "直辖市", location: [121.473701, 31.230416], source: "local" },
      { name: "重庆市", district: "西南", address: "直辖市", location: [106.504962, 29.533155], source: "local" },
      { name: "河北省", district: "华北", address: "省级行政区", location: [114.530235, 38.037433], source: "local" },
      { name: "石家庄市", district: "河北省", address: "省会城市", location: [114.502461, 38.045474], source: "local" },
      { name: "山西省", district: "华北", address: "省级行政区", location: [112.549248, 37.857014], source: "local" },
      { name: "太原市", district: "山西省", address: "省会城市", location: [112.548879, 37.87059], source: "local" },
      { name: "内蒙古自治区", district: "华北", address: "省级行政区", location: [111.670801, 40.818311], source: "local" },
      { name: "呼和浩特市", district: "内蒙古自治区", address: "首府城市", location: [111.75199, 40.84149], source: "local" },
      { name: "辽宁省", district: "东北", address: "省级行政区", location: [123.429096, 41.796767], source: "local" },
      { name: "沈阳市", district: "辽宁省", address: "省会城市", location: [123.431475, 41.805698], source: "local" },
      { name: "吉林省", district: "东北", address: "省级行政区", location: [125.3245, 43.886841], source: "local" },
      { name: "长春市", district: "吉林省", address: "省会城市", location: [125.32357, 43.81602], source: "local" },
      { name: "黑龙江省", district: "东北", address: "省级行政区", location: [126.642464, 45.756967], source: "local" },
      { name: "哈尔滨市", district: "黑龙江省", address: "省会城市", location: [126.534967, 45.803775], source: "local" },
      { name: "江苏省", district: "华东", address: "省级行政区", location: [118.763232, 32.061707], source: "local" },
      { name: "南京市", district: "江苏省", address: "省会城市", location: [118.796877, 32.060255], source: "local" },
      { name: "浙江省", district: "华东", address: "省级行政区", location: [120.153576, 30.287459], source: "local" },
      { name: "杭州市", district: "浙江省", address: "省会城市", location: [120.15507, 30.274084], source: "local" },
      { name: "安徽省", district: "华东", address: "省级行政区", location: [117.283042, 31.86119], source: "local" },
      { name: "合肥市", district: "安徽省", address: "省会城市", location: [117.227219, 31.820591], source: "local" },
      { name: "福建省", district: "华东", address: "省级行政区", location: [119.296494, 26.074508], source: "local" },
      { name: "福州市", district: "福建省", address: "省会城市", location: [119.296411, 26.074286], source: "local" },
      { name: "江西省", district: "华东", address: "省级行政区", location: [115.892151, 28.676493], source: "local" },
      { name: "南昌市", district: "江西省", address: "省会城市", location: [115.857963, 28.682892], source: "local" },
      { name: "山东省", district: "华东", address: "省级行政区", location: [117.000923, 36.675807], source: "local" },
      { name: "济南市", district: "山东省", address: "省会城市", location: [117.120128, 36.651216], source: "local" },
      { name: "河南省", district: "华中", address: "省级行政区", location: [113.665412, 34.757975], source: "local" },
      { name: "郑州市", district: "河南省", address: "省会城市", location: [113.625368, 34.7466], source: "local" },
      { name: "湖北省", district: "华中", address: "省级行政区", location: [114.298572, 30.584355], source: "local" },
      { name: "武汉市", district: "湖北省", address: "省会城市", location: [114.305393, 30.593099], source: "local" },
      { name: "湖南省", district: "华中", address: "省级行政区", location: [112.982279, 28.19409], source: "local" },
      { name: "长沙市", district: "湖南省", address: "省会城市", location: [112.938814, 28.228209], source: "local" },
      { name: "广东省", district: "华南", address: "省级行政区", location: [113.280637, 23.125178], source: "local" },
      { name: "广州市", district: "广东省", address: "省会城市", location: [113.264385, 23.129112], source: "local" },
      { name: "广西壮族自治区", district: "华南", address: "省级行政区", location: [108.320004, 22.82402], source: "local" },
      { name: "南宁市", district: "广西壮族自治区", address: "首府城市", location: [108.366543, 22.817002], source: "local" },
      { name: "海南省", district: "华南", address: "省级行政区", location: [110.33119, 20.031971], source: "local" },
      { name: "海口市", district: "海南省", address: "省会城市", location: [110.198293, 20.044002], source: "local" },
      { name: "四川省", district: "西南", address: "省级行政区", location: [104.065735, 30.659462], source: "local" },
      { name: "成都市", district: "四川省", address: "省会城市", location: [104.066541, 30.572269], source: "local" },
      { name: "贵州省", district: "西南", address: "省级行政区", location: [106.713478, 26.578343], source: "local" },
      { name: "贵阳市", district: "贵州省", address: "省会城市", location: [106.630153, 26.647661], source: "local" },
      { name: "云南省", district: "西南", address: "省级行政区", location: [102.712251, 25.040609], source: "local" },
      { name: "昆明市", district: "云南省", address: "省会城市", location: [102.832891, 24.880095], source: "local" },
      { name: "西藏自治区", district: "西南", address: "省级行政区", location: [91.132212, 29.660361], source: "local" },
      { name: "拉萨市", district: "西藏自治区", address: "首府城市", location: [91.172112, 29.652491], source: "local" },
      { name: "陕西省", district: "西北", address: "省级行政区", location: [108.948024, 34.263161], source: "local" },
      { name: "西安市", district: "陕西省", address: "省会城市", location: [108.93977, 34.341574], source: "local" },
      { name: "甘肃省", district: "西北", address: "省级行政区", location: [103.823557, 36.058039], source: "local" },
      { name: "兰州市", district: "甘肃省", address: "省会城市", location: [103.834304, 36.061089], source: "local" },
      { name: "青海省", district: "西北", address: "省级行政区", location: [101.778916, 36.623178], source: "local" },
      { name: "西宁市", district: "青海省", address: "省会城市", location: [101.778228, 36.617144], source: "local" },
      { name: "宁夏回族自治区", district: "西北", address: "省级行政区", location: [106.278179, 38.46637], source: "local" },
      { name: "银川市", district: "宁夏回族自治区", address: "首府城市", location: [106.230909, 38.487193], source: "local" },
      { name: "新疆维吾尔自治区", district: "西北", address: "省级行政区", location: [87.617733, 43.792818], source: "local" },
      { name: "乌鲁木齐市", district: "新疆维吾尔自治区", address: "首府城市", location: [87.616848, 43.825592], source: "local" },
      { name: "台湾省", district: "港澳台", address: "省级行政区", location: [121.509062, 25.044332], source: "local" },
      { name: "台北市", district: "台湾省", address: "省会城市", location: [121.565417, 25.032969], source: "local" },
      { name: "香港特别行政区", district: "港澳台", address: "特别行政区", location: [114.173355, 22.320048], source: "local" },
      { name: "澳门特别行政区", district: "港澳台", address: "特别行政区", location: [113.54909, 22.198951], source: "local" },
      { name: "深圳市", district: "广东省", address: "副省级城市", location: [114.057868, 22.543099], source: "local" },
      { name: "苏州市", district: "江苏省", address: "地级市", location: [120.619585, 31.299379], source: "local" },
      { name: "无锡市", district: "江苏省", address: "地级市", location: [120.301663, 31.574729], source: "local" },
      { name: "青岛市", district: "山东省", address: "副省级城市", location: [120.38264, 36.067082], source: "local" },
      { name: "宁波市", district: "浙江省", address: "副省级城市", location: [121.549792, 29.868388], source: "local" },
      { name: "厦门市", district: "福建省", address: "副省级城市", location: [118.089425, 24.479834], source: "local" },
      { name: "三亚市", district: "海南省", address: "地级市", location: [109.511909, 18.252847], source: "local" },
      { name: "大连市", district: "辽宁省", address: "副省级城市", location: [121.618622, 38.91459], source: "local" },
      { name: "江苏警官学院", district: "江苏省南京市", address: "高校", location: [118.774556, 31.983291], source: "local" },
    ];

    const normalizeKeyword = (value) =>
      String(value || "")
        .trim()
        .toLowerCase()
        .replace(/\s+/g, "");

    const buildSearchKeywordVariants = (rawKeyword) => {
      const base = String(rawKeyword || "").trim();
      if (!base) return [];
      const collapseRepeatedAdminSegments = (value) => {
        let text = String(value || "").trim();
        if (!text) return "";
        text = text.replace(
          /((?:[^省市区县镇乡街道]{1,12})(?:省|市|区|县|镇|乡|街道))\1+/g,
          "$1"
        );
        text = text.replace(/(自治区|特别行政区)\1+/g, "$1");
        return text.trim();
      };
      const dedupedBase = collapseRepeatedAdminSegments(base);
      const out = [];
      const seen = new Set();
      const push = (value) => {
        const text = String(value || "").trim();
        if (!text) return;
        const token = normalizeKeyword(text);
        if (!token || seen.has(token)) return;
        seen.add(token);
        out.push(text);
      };

      push(base);
      push(dedupedBase);
      push(base.replace(/\s+/g, ""));
      push(dedupedBase.replace(/\s+/g, ""));
      push(base.replace(/[，,。;；:：·•'"“”‘’、/\\()（）【】[\]{}<>]/g, " ").replace(/\s+/g, " ").trim());
      push(dedupedBase.replace(/[，,。;；:：·•'"“”‘’、/\\()（）【】[\]{}<>]/g, " ").replace(/\s+/g, " ").trim());

      const withoutDoor = dedupedBase
        .replace(/[0-9０-９]+(?:号|號|栋|棟|幢|室|楼|樓|层|層|单元|單元|座)/g, " ")
        .replace(/\s+/g, " ")
        .trim();
      push(withoutDoor);

      const noDigits = dedupedBase.replace(/[0-9０-９]+/g, " ").replace(/\s+/g, " ").trim();
      push(noDigits);

      const roadPrefixMatch = String(withoutDoor || noDigits || "")
        .trim()
        .match(/^.*?(省|市|区|县|镇|乡|街道|大道|路|街)/);
      if (roadPrefixMatch && roadPrefixMatch[0]) {
        push(roadPrefixMatch[0]);
      }

      const adminPrefixPattern =
        /^([\u4e00-\u9fa5A-Za-z0-9·•\-]{1,24}?)(特别行政区|自治区|自治州|地区|盟|省|市|区|县|旗|镇|乡|街道)/;
      let tailText = dedupedBase;
      for (let i = 0; i < 6; i += 1) {
        const matched = String(tailText || "").match(adminPrefixPattern);
        if (!matched || !matched[0]) break;
        tailText = String(tailText).slice(matched[0].length).trim();
        push(tailText);
      }

      const tailNoDoor = String(tailText || "")
        .replace(/[0-9０-９]+(?:号|號|栋|棟|幢|室|楼|樓|层|層|单元|單元|座)/g, " ")
        .replace(/\s+/g, " ")
        .trim();
      push(tailNoDoor);

      const tailNoDigits = String(tailNoDoor || tailText || "")
        .replace(/[0-9０-９]+/g, " ")
        .replace(/\s+/g, " ")
        .trim();
      push(tailNoDigits);

      return out.slice(0, 10);
    };

    const sanitizeHintText = (value) =>
      String(value || "")
        .replace(/\?{2,}|？{2,}/g, "")
        .trim();

    const normalizeHintDistrictText = (value) => {
      const text = sanitizeHintText(value);
      if (!text) return "";
      if (/^[?？]+$/.test(text)) return "";
      return text;
    };

    const normalizeHintAddressText = (value, level = "") => {
      const text = sanitizeHintText(value);
      const levelText = String(level || "").trim().toLowerCase();
      const fallback = `行政区(${levelText || "--"})`;
      if (!text) return levelText ? `行政区(${levelText})` : "";
      if (text.startsWith("???(") && text.endsWith(")")) {
        const inside = text.slice(4, -1).trim();
        return `行政区(${inside || levelText || "--"})`;
      }
      if (/\?{2,}|？{2,}/.test(text)) {
        return fallback;
      }
      return text;
    };

    const normalizeHint = (hint) => {
      const row = hint && typeof hint === "object" ? { ...hint } : {};
      const level = String(row.level || "").trim();
      row.district = normalizeHintDistrictText(row.district);
      row.address = normalizeHintAddressText(row.address, level);
      if (!row.source) row.source = "backend";
      return row;
    };

    const withHintToken = (hint) => {
      const normalized = normalizeHint(hint);
      return {
        ...normalized,
        searchToken: normalizeKeyword([normalized.name, normalized.district, normalized.address].join("")),
      };
    };

    const dedupeHintList = (tips) => {
      const out = [];
      const seen = new Set();
      (tips || []).forEach((tip) => {
        if (!tip || !tip.name) return;
        const normalized = normalizeHint(tip);
        const key = [normalized.name, normalized.district, normalized.address]
          .map((part) => String(part || "").trim().toLowerCase())
          .join("|");
        if (!key || seen.has(key)) return;
        seen.add(key);
        out.push(withHintToken(normalized));
      });
      return out;
    };

    const LOCAL_GEO_HINTS_INDEX = dedupeHintList(LOCAL_GEO_HINTS);
    const ADMIN_HINTS_CACHE_KEY = "gis_national_admin_hints_v5";
    let nationalAdminHints = [];
    let nationalAdminHintsPromise = null;
    let offlineAdminLoadPromise = null;

    const setControlsOpen = (isOpen) => {
      if (!controlsPanel || !controlsToggleBtn) return;
      controlsPanel.classList.toggle("is-collapsed", !isOpen);
      controlsToggleBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
      controlsToggleBtn.textContent = isOpen ? "收起图层与筛选" : "图层与筛选";
    };

    if (controlsToggleBtn && !controlsToggleBtn.dataset.bound) {
      controlsToggleBtn.dataset.bound = "1";
      setControlsOpen(false);
      controlsToggleBtn.addEventListener("click", () => {
        const openNow = controlsToggleBtn.getAttribute("aria-expanded") === "true";
        setControlsOpen(!openNow);
      });
    }

    if (diagToggleBtn && !diagToggleBtn.dataset.bound) {
      diagToggleBtn.dataset.bound = "1";
      setDiagnosticsOpen(false);
      diagToggleBtn.addEventListener("click", () => {
        const openNow = diagToggleBtn.getAttribute("aria-expanded") === "true";
        setDiagnosticsOpen(!openNow);
      });
    }

    const readCachedNationalHints = () => {
      try {
        const raw = window.localStorage.getItem(ADMIN_HINTS_CACHE_KEY);
        if (!raw) return [];
        const parsed = JSON.parse(raw);
        if (!Array.isArray(parsed)) return [];
        return dedupeHintList(parsed)
          .filter((tip) => tip.name && (tip.location || tip.adcode))
          .slice(0, 8000);
      } catch (error) {
        return [];
      }
    };

    const writeCachedNationalHints = (tips) => {
      try {
        window.localStorage.setItem(ADMIN_HINTS_CACHE_KEY, JSON.stringify((tips || []).slice(0, 8000)));
      } catch (error) {
        // ignore cache write failure
      }
    };

    nationalAdminHints = readCachedNationalHints();

    const loadOfflineAdminHints = async (refresh = false) => {
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      const timeoutId = window.setTimeout(() => {
        if (controller) controller.abort();
      }, BACKEND_INDEX_TIMEOUT_MS);
      try {
        const query = refresh ? "?refresh=1" : "";
        const resp = await fetch(`/api/gis/location-index/${query}`, {
          method: "GET",
          headers: { Accept: "application/json" },
          credentials: "same-origin",
          signal: controller ? controller.signal : undefined,
        });
        if (!resp.ok) return nationalAdminHints;
        const payload = await resp.json();
        const rows = Array.isArray(payload.items) ? payload.items : [];
        if (!rows.length) return nationalAdminHints;
        const merged = dedupeHintList([...(nationalAdminHints || []), ...rows]);
        nationalAdminHints = merged;
        writeCachedNationalHints(merged);
        return merged;
      } catch (error) {
        return nationalAdminHints;
      } finally {
        window.clearTimeout(timeoutId);
      }
    };

    const resetSuggestionPager = () => {
      suggestionPager.keyword = "";
      suggestionPager.page = 0;
      suggestionPager.hasMore = false;
      suggestionPager.loadingMore = false;
    };

    const buildTipKey = (tip) =>
      normalizeKeyword(
        [
          tip && tip.name ? tip.name : "",
          tip && tip.district ? tip.district : "",
          tip && tip.address ? tip.address : "",
          tip && tip.adcode ? tip.adcode : "",
        ].join("|")
      );

    const serializeTipLocation = (tip) => {
      if (!tip) return null;
      const raw = tip.location || tip.lnglat;
      if (!raw) return null;
      if (Array.isArray(raw) && raw.length >= 2) {
        const lng = Number(raw[0]);
        const lat = Number(raw[1]);
        if (Number.isFinite(lng) && Number.isFinite(lat)) return [lng, lat];
      }
      if (typeof raw === "string") {
        const parts = raw
          .split(",")
          .map((item) => Number(item.trim()))
          .filter((item) => Number.isFinite(item));
        if (parts.length >= 2) return [parts[0], parts[1]];
      }
      if (typeof raw === "object") {
        let lng = Number(raw.lng);
        let lat = Number(raw.lat);
        if (!Number.isFinite(lng) && typeof raw.getLng === "function") {
          lng = Number(raw.getLng());
        }
        if (!Number.isFinite(lat) && typeof raw.getLat === "function") {
          lat = Number(raw.getLat());
        }
        if (Number.isFinite(lng) && Number.isFinite(lat)) return [lng, lat];
      }
      return null;
    };

    const normalizeMemoryPlace = (tip) => {
      const name = String((tip && tip.name) || "").trim();
      const district = String((tip && tip.district) || "").trim();
      const address = String((tip && tip.address) || "").trim();
      const adcode = String((tip && tip.adcode) || "").trim();
      const source = String((tip && tip.source) || "memory").trim();
      const level = String((tip && tip.level) || "").trim();
      const location = serializeTipLocation(tip);
      if (!name && !district) return null;
      return {
        name: name || district,
        district,
        address,
        adcode,
        source,
        level,
        location,
      };
    };

    const readPlaceList = (storageKey, maxCount) => {
      try {
        const raw = window.localStorage.getItem(storageKey);
        if (!raw) return [];
        const parsed = JSON.parse(raw);
        if (!Array.isArray(parsed)) return [];
        return parsed
          .map((item) => normalizeMemoryPlace(item))
          .filter((item) => !!item)
          .slice(0, maxCount);
      } catch (error) {
        return [];
      }
    };

    const writePlaceList = (storageKey, list, maxCount) => {
      try {
        const payload = Array.isArray(list) ? list.slice(0, maxCount) : [];
        window.localStorage.setItem(storageKey, JSON.stringify(payload));
      } catch (error) {
        // ignore
      }
    };

    const refreshFavoriteKeySet = () => {
      favoritePlaceKeySet = new Set(
        favoritePlaces
          .map((item) => buildTipKey(item))
          .filter((item) => !!item)
      );
    };

    const isFavoriteTip = (tip) => {
      const key = buildTipKey(tip);
      if (!key) return false;
      return favoritePlaceKeySet.has(key);
    };

    const upsertRecentPlace = (tip) => {
      const normalized = normalizeMemoryPlace(tip);
      if (!normalized) return;
      const key = buildTipKey(normalized);
      if (!key) return;
      recentPlaces = [
        normalized,
        ...recentPlaces.filter((item) => buildTipKey(item) !== key),
      ].slice(0, MAX_RECENT_PLACE_COUNT);
      writePlaceList(RECENT_PLACES_STORAGE_KEY, recentPlaces, MAX_RECENT_PLACE_COUNT);
      renderSearchMemory();
    };

    const toggleFavoritePlace = (tip) => {
      const normalized = normalizeMemoryPlace(tip);
      if (!normalized) return false;
      const key = buildTipKey(normalized);
      if (!key) return false;
      const existing = favoritePlaces.findIndex((item) => buildTipKey(item) === key);
      if (existing >= 0) {
        favoritePlaces = favoritePlaces.filter((_, idx) => idx !== existing);
      } else {
        favoritePlaces = [normalized, ...favoritePlaces].slice(0, MAX_FAVORITE_PLACE_COUNT);
      }
      writePlaceList(FAVORITE_PLACES_STORAGE_KEY, favoritePlaces, MAX_FAVORITE_PLACE_COUNT);
      refreshFavoriteKeySet();
      renderSearchMemory();
      return existing < 0;
    };

    const renderMemoryList = (container, list, type) => {
      if (!container) return;
      if (!Array.isArray(list) || !list.length) {
        container.innerHTML = '<span class="gis-memory-empty">暂无</span>';
        return;
      }
      container.innerHTML = list
        .map((item, idx) => {
          const title = safeText(item.name || item.district || "地点", "地点");
          const meta = safeText([item.district, item.address].filter((part) => !!part).join(" "), "");
          return `
            <button
              type="button"
              class="gis-memory-chip ${type === "favorite" ? "favorite" : "recent"}"
              data-memory-type="${type}"
              data-memory-index="${idx}"
              title="${escapeHtml(meta || title)}"
            >
              ${escapeHtml(title)}
            </button>
          `;
        })
        .join("");
    };

    const renderSearchMemory = () => {
      renderMemoryList(favoriteListEl, favoritePlaces, "favorite");
      renderMemoryList(recentListEl, recentPlaces, "recent");
      if (searchMemory) {
        const hasData = favoritePlaces.length > 0 || recentPlaces.length > 0;
        searchMemory.classList.toggle("hidden", !hasData);
      }
      if (recentClearBtn) {
        recentClearBtn.disabled = recentPlaces.length === 0;
      }
    };

    const getVisibleSuggestionRows = () => {
      if (!searchSuggestions) return [];
      return Array.from(searchSuggestions.querySelectorAll(".gis-location-suggestion[data-tip-index]"));
    };

    const applyActiveSuggestionState = (scrollIntoView = false) => {
      const rows = getVisibleSuggestionRows();
      rows.forEach((row, idx) => {
        const isActive = idx === activeSuggestionIndex;
        row.classList.toggle("is-active", isActive);
        row.setAttribute("aria-selected", isActive ? "true" : "false");
        if (isActive && scrollIntoView && typeof row.scrollIntoView === "function") {
          row.scrollIntoView({ block: "nearest" });
        }
      });
    };

    const setActiveSuggestionIndex = (nextIndex, options = {}) => {
      const total = Array.isArray(suggestionTips) ? suggestionTips.length : 0;
      if (!total) {
        activeSuggestionIndex = -1;
        return;
      }
      const value = Number(nextIndex);
      const target = Number.isFinite(value) ? Math.trunc(value) : 0;
      activeSuggestionIndex = Math.max(0, Math.min(total - 1, target));
      applyActiveSuggestionState(Boolean(options.scrollIntoView));
    };

    const moveActiveSuggestion = (delta) => {
      const total = Array.isArray(suggestionTips) ? suggestionTips.length : 0;
      if (!total) return;
      if (activeSuggestionIndex < 0 || activeSuggestionIndex >= total) {
        setActiveSuggestionIndex(delta > 0 ? 0 : total - 1, { scrollIntoView: true });
        return;
      }
      const next = (activeSuggestionIndex + delta + total) % total;
      setActiveSuggestionIndex(next, { scrollIntoView: true });
    };

    favoritePlaces = readPlaceList(FAVORITE_PLACES_STORAGE_KEY, MAX_FAVORITE_PLACE_COUNT);
    recentPlaces = readPlaceList(RECENT_PLACES_STORAGE_KEY, MAX_RECENT_PLACE_COUNT);
    refreshFavoriteKeySet();
    renderSearchMemory();

    const hideSearchSuggestions = () => {
      if (!searchSuggestions) return;
      searchSuggestions.classList.add("hidden");
      searchSuggestions.innerHTML = "";
      activeSuggestionIndex = -1;
      suggestionTips = [];
      resetSuggestionPager();
    };

    const showSuggestionMessage = (message) => {
      if (!searchSuggestions) return;
      searchSuggestions.innerHTML = `<div class="gis-location-suggestion-empty">${escapeHtml(
        message
      )}</div>`;
      searchSuggestions.classList.remove("hidden");
      activeSuggestionIndex = -1;
      suggestionTips = [];
      suggestionPager.loadingMore = false;
    };

    const renderSearchSuggestions = (tips, options = {}) => {
      if (!searchSuggestions) return;
      if (!Array.isArray(tips) || !tips.length) {
        hideSearchSuggestions();
        return;
      }
      if (activeSuggestionIndex < 0 || activeSuggestionIndex >= tips.length || !options.keepActive) {
        activeSuggestionIndex = 0;
      }
      const showLoadMore = Boolean(options.showLoadMore);
      const loadingMore = Boolean(options.loadingMore);
      const footerMessage = String(options.footerMessage || "").trim();
      const listHtml = tips
        .map((tip, idx) => {
          const title = safeText(tip.name || tip.district || tip.address || "未知地点", "未知地点");
          const meta = safeText(
            [tip.district, tip.address].filter((part) => !!part).join(" "),
            "位置候选"
          );
          const isActive = idx === activeSuggestionIndex;
          const favoriteOn = isFavoriteTip(tip);
          const favoriteText = favoriteOn ? "★" : "☆";
          const favoriteTitle = favoriteOn ? "取消收藏" : "收藏地点";
          return `
            <div
              class="gis-location-suggestion${isActive ? " is-active" : ""}"
              data-tip-index="${idx}"
              role="option"
              aria-selected="${isActive ? "true" : "false"}"
            >
              <button type="button" class="gis-location-suggestion-main" data-tip-index="${idx}">
                <span class="gis-location-suggestion-title">${title}</span>
                <span class="gis-location-suggestion-meta">${meta}</span>
              </button>
              <button
                type="button"
                class="gis-suggestion-favorite${favoriteOn ? " is-on" : ""}"
                data-favorite-index="${idx}"
                title="${favoriteTitle}"
                aria-label="${favoriteTitle}"
              >
                ${favoriteText}
              </button>
            </div>
          `;
        })
        .join("");
      let footerHtml = "";
      if (showLoadMore) {
        footerHtml = `
          <button
            type="button"
            class="gis-location-suggestion-more"
            data-load-more="1"
            ${loadingMore ? "disabled" : ""}
          >
            ${loadingMore ? "加载中..." : "加载更多"}
          </button>
        `;
      } else if (footerMessage) {
        footerHtml = `<div class="gis-location-suggestion-empty">${escapeHtml(footerMessage)}</div>`;
      }
      searchSuggestions.innerHTML = `${listHtml}${footerHtml}`;
      searchSuggestions.classList.remove("hidden");
      applyActiveSuggestionState(false);
    };

    const parseTipLocation = (tip) => {
      if (!tip) return null;
      const raw = tip.location || tip.lnglat;
      if (!raw) return null;
      if (Array.isArray(raw) && raw.length >= 2) {
        const lng = Number(raw[0]);
        const lat = Number(raw[1]);
        if (Number.isFinite(lng) && Number.isFinite(lat)) {
          return [lng, lat];
        }
      }
      if (typeof raw === "string") {
        const parts = raw
          .split(",")
          .map((item) => Number(item.trim()))
          .filter((item) => Number.isFinite(item));
        if (parts.length >= 2) return [parts[0], parts[1]];
      }
      if (typeof raw === "object") {
        if (typeof raw.getLng === "function" && typeof raw.getLat === "function") {
          const lng = Number(raw.getLng());
          const lat = Number(raw.getLat());
          if (Number.isFinite(lng) && Number.isFinite(lat)) {
            return [lng, lat];
          }
        }
        const lng = Number(raw.lng);
        const lat = Number(raw.lat);
        if (Number.isFinite(lng) && Number.isFinite(lat)) {
          return [lng, lat];
        }
      }
      return null;
    };

    const clearSearchBoundary = () => {
      if (!Array.isArray(searchBoundaryPolygons) || !searchBoundaryPolygons.length) return;
      searchBoundaryPolygons.forEach((polygon) => {
        if (polygon && typeof polygon.setMap === "function") {
          polygon.setMap(null);
        }
      });
      searchBoundaryPolygons = [];
    };

    const drawSearchBoundary = (boundaryPaths, options = {}) => {
      clearSearchBoundary();
      if (!Array.isArray(boundaryPaths) || !boundaryPaths.length) return false;
      if (!window.AMap || typeof window.AMap.Polygon !== "function") return false;
      const polygons = [];
      boundaryPaths.slice(0, 12).forEach((rawRing) => {
        if (!Array.isArray(rawRing) || rawRing.length < 3) return;
        const ring = rawRing
          .map((pt) => {
            if (!Array.isArray(pt) || pt.length < 2) return null;
            const lng = Number(pt[0]);
            const lat = Number(pt[1]);
            if (!Number.isFinite(lng) || !Number.isFinite(lat)) return null;
            return [lng, lat];
          })
          .filter((pt) => Array.isArray(pt));
        if (ring.length < 3) return;
        const polygon = new window.AMap.Polygon({
          path: ring,
          strokeColor: "#22d3ee",
          strokeWeight: 3,
          strokeOpacity: 0.92,
          fillColor: "#22d3ee",
          fillOpacity: 0.12,
          zIndex: 82,
        });
        polygon.setMap(map);
        polygons.push(polygon);
      });
      if (!polygons.length) return false;
      searchBoundaryPolygons = polygons;
      if (options.fitView !== false) {
        const overlays = searchMarker ? [...polygons, searchMarker] : [...polygons];
        if (overlays.length && typeof map.setFitView === "function") {
          map.setFitView(overlays, false, [90, 220, 90, 90], 16);
        }
      }
      return true;
    };

    const showLocationToast = (message, type = "success") => {
      if (!locationToast) return;
      const text = String(message || "").trim();
      if (!text) return;
      locationToast.textContent = text;
      locationToast.classList.remove("hidden");
      locationToast.classList.remove("is-error", "is-show");
      if (type === "error") {
        locationToast.classList.add("is-error");
      }
      window.requestAnimationFrame(() => {
        locationToast.classList.add("is-show");
      });
      if (toastHideTimer) {
        window.clearTimeout(toastHideTimer);
      }
      toastHideTimer = window.setTimeout(() => {
        locationToast.classList.remove("is-show");
        window.setTimeout(() => {
          locationToast.classList.add("hidden");
        }, 220);
      }, 2200);
    };

    const syncPublicIpChangeReminder = (nextPublicIp, errorCode = "") => {
      const currentIp = normalizePublicIpText(nextPublicIp);
      if (!currentIp) return;
      const previousIp = normalizePublicIpText(readLocalText(GIS_PUBLIC_IP_STORAGE_KEY));
      writeLocalText(GIS_PUBLIC_IP_STORAGE_KEY, currentIp);
      if (!previousIp || previousIp === currentIp) return;
      const codeUpper = String(errorCode || "").trim().toUpperCase();
      const needWhitelist = ["10005", "INVALID_USER_IP", "USERKEY_PLAT_NOMATCH"].includes(codeUpper);
      const detailMessage = needWhitelist
        ? `检测到出口IP变化：${previousIp} -> ${currentIp}。请到高德控制台更新白名单。`
        : `检测到出口IP变化：${previousIp} -> ${currentIp}。`;
      updateDiagnostics({
        publicIp: currentIp,
        message: detailMessage,
      });
      setDiagnosticsOpen(true);
      showLocationToast(
        needWhitelist
          ? `网络已切换，新公网IP：${currentIp}（请更新高德白名单）`
          : `网络已切换，新公网IP：${currentIp}`,
        "error"
      );
    };

    const animateSearchMarker = () => {
      if (!searchMarker || typeof searchMarker.setAnimation !== "function") return;
      if (markerAnimTimer) {
        window.clearTimeout(markerAnimTimer);
      }
      try {
        const bounceAnim =
          window.AMap && window.AMap.Animation && window.AMap.Animation.BOUNCE
            ? window.AMap.Animation.BOUNCE
            : "AMAP_ANIMATION_BOUNCE";
        searchMarker.setAnimation(bounceAnim);
        markerAnimTimer = window.setTimeout(() => {
          if (searchMarker && typeof searchMarker.setAnimation === "function") {
            searchMarker.setAnimation(null);
          }
        }, 860);
      } catch (error) {
        // ignore animation failure
      }
    };

    const moveMapSmooth = (pos, zoom = 15) => {
      const targetZoom = Number(zoom);
      try {
        if (typeof map.setZoomAndCenter === "function") {
          map.setZoomAndCenter(Number.isFinite(targetZoom) ? targetZoom : 15, pos);
        } else if (typeof map.panTo === "function") {
          map.panTo(pos);
          if (Number.isFinite(targetZoom) && typeof map.setZoom === "function") {
            map.setZoom(targetZoom);
          }
        } else {
          map.setZoomAndCenter(Number.isFinite(targetZoom) ? targetZoom : 15, pos);
        }
      } catch (error) {
        map.setZoomAndCenter(Number.isFinite(targetZoom) ? targetZoom : 15, pos);
      }
    };

    const stabilizeMapCenter = (pos, zoom = 15) => {
      const targetZoom = Number(zoom);
      const applyCenter = () => {
        try {
          if (!map || !Array.isArray(pos) || pos.length < 2) return;
          if (typeof map.setCenter === "function") {
            map.setCenter(pos);
          } else if (typeof map.panTo === "function") {
            map.panTo(pos);
          }
          if (Number.isFinite(targetZoom) && typeof map.getZoom === "function" && typeof map.setZoom === "function") {
            const currentZoom = Number(map.getZoom());
            if (!Number.isFinite(currentZoom) || currentZoom < targetZoom - 0.2) {
              map.setZoom(targetZoom);
            }
          }
        } catch (error) {
          // ignore center stabilization failure
        }
      };
      window.setTimeout(applyCenter, 80);
      window.setTimeout(applyCenter, 220);
    };

    const focusLocation = (lng, lat, titleText, options = {}) => {
      if (!Number.isFinite(lng) || !Number.isFinite(lat)) return false;
      if (!options.keepBoundary) {
        clearSearchBoundary();
      }
      const pos = [lng, lat];
      const zoom = Number.isFinite(Number(options.zoom)) ? Number(options.zoom) : 16;
      if (options.move !== false) {
        moveMapSmooth(pos, zoom);
      }
      if (options.centerFix !== false) {
        stabilizeMapCenter(pos, zoom);
      }
      if (!searchMarker) {
        searchMarker = new window.AMap.Marker({
          position: pos,
          title: titleText || "搜索定位",
          zIndex: 80,
          icon: "https://webapi.amap.com/theme/v1.3/markers/n/mark_r.png",
        });
      } else {
        searchMarker.setPosition(pos);
        searchMarker.setTitle(titleText || "搜索定位");
      }
      searchMarker.setMap(map);
      animateSearchMarker();
      if (options.toast !== false) {
        const toastTitle = String(options.toastTitle || titleText || "目标地点").trim();
        showLocationToast(`定位成功：${toastTitle}`, "success");
      }
      return true;
    };

    const ensureSearchPlugins = async () => {
      if (
        autoCompleteService &&
        geocoderService &&
        placeSearchServiceGlobal &&
        placeSearchServiceCityHint &&
        districtSearchService
      ) {
        return true;
      }
      if (searchPluginReady) {
        return searchPluginReady;
      }
      searchPluginReady = new Promise((resolve) => {
        let settled = false;
        const finalize = (ready) => {
          if (settled) return;
          settled = true;
          if (!ready) {
            searchPluginReady = null;
          }
          resolve(Boolean(ready));
        };
        if (!window.AMap || typeof window.AMap.plugin !== "function") {
          finalize(false);
          return;
        }
        if (
          typeof window.AMap.AutoComplete === "function" &&
          typeof window.AMap.Geocoder === "function" &&
          typeof window.AMap.PlaceSearch === "function" &&
          typeof window.AMap.DistrictSearch === "function"
        ) {
          try {
            autoCompleteService =
              autoCompleteService ||
              new window.AMap.AutoComplete({
                city: "",
                citylimit: false,
              });
            geocoderService = geocoderService || new window.AMap.Geocoder({ city: "" });
            placeSearchServiceGlobal =
              placeSearchServiceGlobal ||
              new window.AMap.PlaceSearch({
                city: "",
                citylimit: false,
                pageSize: 30,
                pageIndex: 1,
                extensions: "all",
              });
            placeSearchServiceCityHint =
              placeSearchServiceCityHint ||
              new window.AMap.PlaceSearch({
                city: "",
                citylimit: true,
                pageSize: 30,
                pageIndex: 1,
                extensions: "all",
              });
            districtSearchService =
              districtSearchService ||
              new window.AMap.DistrictSearch({
                level: "district",
                subdistrict: 0,
                extensions: "base",
              });
            finalize(true);
          } catch (error) {
            console.warn("地图搜索服务实例化失败", error);
            finalize(false);
          }
          return;
        }
        const timeoutId = window.setTimeout(() => {
          console.warn("地图搜索插件加载超时");
          finalize(false);
        }, SEARCH_PLUGIN_TIMEOUT_MS);
        try {
          window.AMap.plugin(
            ["AMap.AutoComplete", "AMap.Geocoder", "AMap.PlaceSearch", "AMap.DistrictSearch"],
            () => {
            window.clearTimeout(timeoutId);
            try {
              autoCompleteService =
                autoCompleteService ||
                new window.AMap.AutoComplete({
                  city: "",
                  citylimit: false,
                });
              geocoderService = geocoderService || new window.AMap.Geocoder({ city: "" });
              placeSearchServiceGlobal =
                placeSearchServiceGlobal ||
                new window.AMap.PlaceSearch({
                  city: "",
                  citylimit: false,
                  pageSize: 30,
                  pageIndex: 1,
                  extensions: "all",
                });
              placeSearchServiceCityHint =
                placeSearchServiceCityHint ||
                new window.AMap.PlaceSearch({
                  city: "",
                  citylimit: true,
                  pageSize: 30,
                  pageIndex: 1,
                  extensions: "all",
                });
              districtSearchService =
                districtSearchService ||
                new window.AMap.DistrictSearch({
                  level: "district",
                  subdistrict: 0,
                  extensions: "base",
                });
              finalize(true);
            } catch (error) {
              console.warn("地图搜索插件初始化失败", error);
              finalize(false);
            }
            }
          );
        } catch (error) {
          window.clearTimeout(timeoutId);
          console.warn("地图搜索插件调用失败", error);
          finalize(false);
        }
      });
      return searchPluginReady;
    };

    const ensureNationalAdminHints = async () => {
      if (nationalAdminHints.length >= NATIONAL_HINTS_READY_COUNT) {
        return nationalAdminHints;
      }
      if (!offlineAdminLoadPromise) {
        offlineAdminLoadPromise = loadOfflineAdminHints(false).finally(() => {
          offlineAdminLoadPromise = null;
        });
      }
      const offlineHints = await offlineAdminLoadPromise;
      if (Array.isArray(offlineHints) && offlineHints.length >= NATIONAL_HINTS_READY_COUNT) {
        return offlineHints;
      }
      if (nationalAdminHintsPromise) {
        return nationalAdminHintsPromise;
      }
      nationalAdminHintsPromise = (async () => {
        const ready = await ensureSearchPlugins();
        if (!ready || !window.AMap || typeof window.AMap.DistrictSearch !== "function") {
          nationalAdminHintsPromise = null;
          return nationalAdminHints;
        }
        const root = await withSearchTimeout((resolve) => {
          try {
            const districtSearch = new window.AMap.DistrictSearch({
              level: "country",
              subdistrict: 3,
              extensions: "base",
            });
            districtSearch.search("中国", (status, result) => {
              if (
                status !== "complete" ||
                !result ||
                !Array.isArray(result.districtList) ||
                !result.districtList.length
              ) {
                resolve(null);
                return;
              }
              resolve(result.districtList[0]);
            });
          } catch (error) {
            resolve(null);
          }
        }, null);

        if (!root) {
          nationalAdminHintsPromise = null;
          return nationalAdminHints;
        }

        const flattened = [];
        const walkDistrict = (node, trail) => {
          if (!node || !node.name) return;
          const currentTrail = Array.isArray(trail) ? trail : [];
          const centerPos = parseTipLocation({ location: node.center });
          flattened.push(
            withHintToken({
              name: node.name,
              district: currentTrail.join(""),
              address: node.level ? `行政区(${node.level})` : "行政区",
              location: centerPos || node.center || null,
              source: "national",
              adcode: node.adcode || "",
            })
          );
          const children = Array.isArray(node.districtList) ? node.districtList : [];
          children.forEach((child) => walkDistrict(child, [...currentTrail, node.name]));
        };

        const provinces = Array.isArray(root.districtList) ? root.districtList : [];
        provinces.forEach((province) => walkDistrict(province, []));

        if (!flattened.length) {
          nationalAdminHintsPromise = null;
          return nationalAdminHints;
        }
        nationalAdminHints = dedupeHintList(flattened);
        writeCachedNationalHints(nationalAdminHints);
        return nationalAdminHints;
      })();
      return nationalAdminHintsPromise;
    };

    const withSearchTimeout = (executor, fallbackValue) =>
      new Promise((resolve) => {
        let settled = false;
        const finalize = (value) => {
          if (settled) return;
          settled = true;
          window.clearTimeout(timeoutId);
          resolve(value);
        };
        const timeoutId = window.setTimeout(() => {
          finalize(fallbackValue);
        }, SEARCH_REQUEST_TIMEOUT_MS);
        try {
          executor(finalize);
        } catch (error) {
          console.warn("地图搜索请求异常", error);
          finalize(fallbackValue);
        }
      });

    const parseBackendSearchHint = (payload, statusCode = 0) => {
      const body = payload && typeof payload === "object" ? payload : {};
      const errorCode = String(body.error || "").trim();
      const message = String(body.message || "").trim();
      const warnings = Array.isArray(body.warnings)
        ? body.warnings
            .map((item) => String(item || "").trim())
            .filter((item) => !!item)
        : [];
      const amapCodeMap = {
        USERKEY_PLAT_NOMATCH:
          "高德 Key 平台不匹配：请在高德控制台为该 Key 开通 Web 服务，并绑定当前服务器 IP",
        INVALID_USER_IP:
          "当前服务器出口 IP 未在高德白名单：请到该 Web 服务 Key 的白名单中添加当前公网 IP",
        INVALID_USER_KEY: "高德 Key 无效，请检查 AMAP_WEB_KEY 是否正确",
        SERVICE_NOT_AVAILABLE: "当前 Key 未开通该高德服务，请在控制台启用相关 Web 服务接口",
        DAILY_QUERY_OVER_LIMIT: "高德接口当日配额已用尽，请提升配额或更换 Key",
        USER_DAILY_QUERY_OVER_LIMIT: "高德接口当日配额已用尽，请提升配额或更换 Key",
        ACCESS_TOO_FREQUENT: "请求过于频繁，请稍后重试",
        IP_QUERY_OVER_LIMIT: "当前服务器 IP 调用超限，请检查高德控制台配额设置",
        INVALID_USER_SCODE: "高德安全签名校验失败，请检查安全码与签名配置",
      };
      const parseKnownCode = (text) => {
        const raw = String(text || "").trim();
        if (!raw) return "";
        if (amapCodeMap[raw]) return amapCodeMap[raw];
        const maybeCode = raw.includes(":") ? raw.split(":").pop().trim() : raw;
        if (amapCodeMap[maybeCode]) return amapCodeMap[maybeCode];
        return "";
      };

      if (message) return message;
      if (errorCode) {
        const mapped = parseKnownCode(errorCode);
        if (mapped) return mapped;
        const map = {
          auth_required: "请先登录后再进行地区检索",
          forbidden: "当前账号无权限执行该检索操作",
          amap_key_missing: "未配置高德 Web 服务 Key（AMAP_WEB_KEY）",
          method_not_allowed: "检索接口请求方式错误",
        };
        if (map[errorCode]) return map[errorCode];
        return `检索服务错误：${errorCode}`;
      }
      if (warnings.length) {
        const mapped = parseKnownCode(warnings[0]);
        if (mapped) return mapped;
        return `检索提示：${warnings[0]}`;
      }
      if (Number(statusCode) >= 400) {
        return `检索接口异常（HTTP ${statusCode}）`;
      }
      return "";
    };

    const extractBackendErrorCode = (payload) => {
      const body = payload && typeof payload === "object" ? payload : {};
      const debug = body.debug && typeof body.debug === "object" ? body.debug : {};
      const fromDebug = String(debug.last_error_code || "").trim();
      if (fromDebug) return fromDebug;
      const rawError = String(body.error || "").trim();
      if (rawError) return rawError;
      const warningList = Array.isArray(body.warnings)
        ? body.warnings
            .map((item) => String(item || "").trim())
            .filter((item) => !!item)
        : [];
      if (!warningList.length) return "";
      const first = warningList[0];
      return first.includes(":") ? String(first.split(":").pop() || "").trim() : first;
    };

    const searchBackendTips = async (keyword, options = {}) => {
      const term = String(keyword || "").trim();
      const requestedPage = Math.max(1, Math.floor(Number(options.page) || 1));
      const requestedLimit = Math.max(
        1,
        Math.min(50, Math.floor(Number(options.limit) || BACKEND_SUGGESTION_PAGE_SIZE))
      );
      if (!term) {
        return {
          tips: [],
          message: "",
          hasMore: false,
          page: requestedPage,
          limit: requestedLimit,
          provider: "",
          fallback: "",
          errorCode: "",
        };
      }
      const startedAt =
        typeof window !== "undefined" && window.performance && typeof window.performance.now === "function"
          ? window.performance.now()
          : Date.now();
      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      const timeoutId = window.setTimeout(() => {
        if (controller) controller.abort();
      }, BACKEND_SEARCH_TIMEOUT_MS);
      try {
        const resp = await fetch(
          `/api/gis/location-search/?q=${encodeURIComponent(term)}&limit=${requestedLimit}&page=${requestedPage}`,
          {
            method: "GET",
            headers: { Accept: "application/json" },
            credentials: "same-origin",
            signal: controller ? controller.signal : undefined,
          }
        );
        let payload = {};
        try {
          payload = await resp.json();
        } catch (error) {
          payload = {};
        }
        const debug = payload && typeof payload.debug === "object" ? payload.debug : {};
        const parsedLatency = Number(debug.latency_ms);
        const fallbackLatencyRaw =
          typeof window !== "undefined" && window.performance && typeof window.performance.now === "function"
            ? window.performance.now() - startedAt
            : Date.now() - startedAt;
        const fallbackLatency = Math.max(0, Math.round(Number(fallbackLatencyRaw) || 0));
        const latencyMs = Number.isFinite(parsedLatency) ? Math.max(0, Math.round(parsedLatency)) : fallbackLatency;
        const errorCode = extractBackendErrorCode(payload) || "--";
        updateDiagnostics({
          amapJsKeyMasked: String(debug.amap_js_key_masked || "").trim() || undefined,
          amapWebKeyMasked: String(debug.amap_web_key_masked || "").trim() || undefined,
          lastErrorCode: errorCode,
          latencyMs,
        });
        const maybeAutoProbeDiagnostics = () => {
          const code = String(errorCode || "").trim().toUpperCase();
          if (!["10005", "INVALID_USER_IP", "USERKEY_PLAT_NOMATCH"].includes(code)) return;
          const now = Date.now();
          if (diagAutoRunning) return;
          if (now - Number(diagAutoLastAt || 0) < 15000) return;
          diagAutoRunning = true;
          diagAutoLastAt = now;
          Promise.resolve()
            .then(() => runSearchDiagnostics({ silent: true }))
            .catch(() => {})
            .finally(() => {
              diagAutoRunning = false;
            });
        };
        maybeAutoProbeDiagnostics();
        const message = parseBackendSearchHint(payload, resp.status);
        const provider = String(payload && payload.provider ? payload.provider : "").trim();
        const fallback = String(payload && payload.fallback ? payload.fallback : "").trim();
        if (!resp.ok) {
          return {
            tips: [],
            message,
            hasMore: false,
            page: requestedPage,
            limit: requestedLimit,
            provider,
            fallback,
            errorCode,
          };
        }
        const rows = Array.isArray(payload.items) ? payload.items : [];
        const tips = rows
          .map((row) => {
            const location = row && row.location ? row.location : row && row.lnglat ? row.lnglat : null;
            const normalized = normalizeHint({
              name: row && row.name ? String(row.name) : "",
              district: row && row.district ? String(row.district) : "",
              address: row && row.address ? String(row.address) : "",
              location,
              source: row && row.source ? String(row.source) : "backend",
              adcode: row && row.adcode ? String(row.adcode) : "",
              level: row && row.level ? String(row.level) : "",
            });
            return normalized;
          })
          .filter((row) => row.name || row.district || row.address);
        const payloadPage = Number(payload.page);
        const payloadLimit = Number(payload.limit);
        const page = Number.isFinite(payloadPage) && payloadPage > 0 ? Math.floor(payloadPage) : requestedPage;
        const limit =
          Number.isFinite(payloadLimit) && payloadLimit > 0 ? Math.floor(payloadLimit) : requestedLimit;
        const hasMore =
          payload.has_more === true ||
          payload.has_more === 1 ||
          payload.has_more === "1" ||
          String(payload.has_more || "").toLowerCase() === "true";
        const isOfflineFallback = provider.includes("offline_admin") || fallback === "offline_admin_index";
        if (tips.length && !isOfflineFallback) {
          updateDiagnostics({ lastErrorCode: "--", latencyMs });
        }
        const backendMessage = tips.length
          ? isOfflineFallback
            ? "当前为离线行政区近似检索，地点可能不够精确"
            : ""
          : message;
        return {
          tips,
          message: backendMessage,
          hasMore,
          page,
          limit,
          provider,
          fallback,
          errorCode,
        };
      } catch (error) {
        const errorName = String(error && error.name ? error.name : "");
        const fallbackLatencyRaw =
          typeof window !== "undefined" && window.performance && typeof window.performance.now === "function"
            ? window.performance.now() - startedAt
            : Date.now() - startedAt;
        const fallbackLatency = Math.max(0, Math.round(Number(fallbackLatencyRaw) || 0));
        if (errorName === "AbortError") {
          updateDiagnostics({ lastErrorCode: "CLIENT_TIMEOUT", latencyMs: fallbackLatency });
          return {
            tips: [],
            message: "检索接口超时，请检查网络或 Key 权限",
            hasMore: false,
            page: requestedPage,
            limit: requestedLimit,
            provider: "",
            fallback: "",
            errorCode: "CLIENT_TIMEOUT",
          };
        }
        updateDiagnostics({ lastErrorCode: "CLIENT_FETCH_ERROR", latencyMs: fallbackLatency });
        return {
          tips: [],
          message: "检索接口请求失败，请稍后重试",
          hasMore: false,
          page: requestedPage,
          limit: requestedLimit,
          provider: "",
          fallback: "",
          errorCode: "CLIENT_FETCH_ERROR",
        };
      } finally {
        window.clearTimeout(timeoutId);
      }
    };

    const runSearchDiagnostics = async (options = {}) => {
      const silent = options && options.silent === true;
      if (!diagRunBtn) return;
      if (diagRunBtn.dataset.loading === "1") return;

      const startedAt =
        typeof window !== "undefined" && window.performance && typeof window.performance.now === "function"
          ? window.performance.now()
          : Date.now();
      diagRunBtn.dataset.loading = "1";
      if (!silent) {
        diagRunBtn.disabled = true;
        diagRunBtn.textContent = "诊断中...";
        updateDiagnostics({ message: "正在校验高德链路..." });
      }

      try {
        const resp = await fetch("/api/gis/search-diagnose/", {
          method: "GET",
          headers: { Accept: "application/json" },
          credentials: "same-origin",
        });
        let payload = {};
        try {
          payload = await resp.json();
        } catch (error) {
          payload = {};
        }
        const latencyRaw =
          typeof window !== "undefined" && window.performance && typeof window.performance.now === "function"
            ? window.performance.now() - startedAt
            : Date.now() - startedAt;
        const fallbackLatency = Math.max(0, Math.round(Number(latencyRaw) || 0));
        const backendLatency = Number(payload && payload.latency_ms);
        const latencyMs = Number.isFinite(backendLatency) ? Math.max(0, Math.round(backendLatency)) : fallbackLatency;
        const errorCode = String(payload && payload.error_code ? payload.error_code : "").trim();
        const errorCodeValue = errorCode || (resp.ok && payload.ok ? "--" : "DIAG_FAILED");
        const publicIpValue = String(payload && payload.public_ip ? payload.public_ip : "").trim();
        const message = String(payload && payload.message ? payload.message : "").trim();
        updateDiagnostics({
          amapJsKeyMasked: String(payload && payload.amap_js_key_masked ? payload.amap_js_key_masked : "").trim() || undefined,
          amapWebKeyMasked: String(payload && payload.amap_web_key_masked ? payload.amap_web_key_masked : "").trim() || undefined,
          publicIp: publicIpValue || "--",
          lastErrorCode: errorCodeValue,
          latencyMs,
          message: message || (payload && payload.ok ? "高德检索链路正常" : "诊断失败"),
        });
        syncPublicIpChangeReminder(publicIpValue, errorCodeValue);
      } catch (error) {
        const latencyRaw =
          typeof window !== "undefined" && window.performance && typeof window.performance.now === "function"
            ? window.performance.now() - startedAt
            : Date.now() - startedAt;
        const fallbackLatency = Math.max(0, Math.round(Number(latencyRaw) || 0));
        updateDiagnostics({
          lastErrorCode: "DIAG_FETCH_ERROR",
          latencyMs: fallbackLatency,
          message: "诊断请求失败，请稍后重试",
        });
      } finally {
        diagRunBtn.dataset.loading = "0";
        if (!silent) {
          diagRunBtn.disabled = false;
          diagRunBtn.textContent = "一键校验";
        }
      }
    };

    const copyTextToClipboard = async (value) => {
      const text = String(value || "").trim();
      if (!text) return false;
      if (navigator && navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(text);
        return true;
      }
      const textarea = document.createElement("textarea");
      textarea.value = text;
      textarea.setAttribute("readonly", "readonly");
      textarea.style.position = "fixed";
      textarea.style.top = "-9999px";
      document.body.appendChild(textarea);
      textarea.select();
      let ok = false;
      try {
        ok = document.execCommand("copy");
      } catch (error) {
        ok = false;
      } finally {
        document.body.removeChild(textarea);
      }
      return ok;
    };

    const copyCurrentPublicIp = async () => {
      if (!diagCopyIpBtn) return;
      if (diagCopyIpBtn.dataset.loading === "1") return;
      const ip = String(diagState.publicIp || "").trim();
      if (!ip || ip === "--") {
        updateDiagnostics({ message: "当前还没有公网 IP，请先点“一键校验”后再复制" });
        return;
      }
      diagCopyIpBtn.dataset.loading = "1";
      diagCopyIpBtn.disabled = true;
      diagCopyIpBtn.textContent = "复制中...";
      try {
        const ok = await copyTextToClipboard(ip);
        if (ok) {
          updateDiagnostics({ message: `已复制公网 IP：${ip}` });
        } else {
          updateDiagnostics({ message: "复制失败，请手动复制公网 IP" });
        }
      } catch (error) {
        updateDiagnostics({ message: "复制失败，请手动复制公网 IP" });
      } finally {
        diagCopyIpBtn.dataset.loading = "0";
        diagCopyIpBtn.disabled = false;
        diagCopyIpBtn.textContent = "复制公网IP";
      }
    };

    const geocodeKeyword = async (keyword) =>
      withSearchTimeout((resolve) => {
        if (!geocoderService || !keyword) {
          resolve(null);
          return;
        }
        geocoderService.getLocation(keyword, (status, result) => {
          if (status !== "complete" || !result || !Array.isArray(result.geocodes)) {
            resolve(null);
            return;
          }
          const firstGeo = result.geocodes.find(
            (item) => item && item.location && Number.isFinite(Number(item.location.lng))
          );
          if (!firstGeo || !firstGeo.location) {
            resolve(null);
            return;
          }
          resolve({
            lng: Number(firstGeo.location.lng),
            lat: Number(firstGeo.location.lat),
            label: firstGeo.formattedAddress || keyword,
          });
        }, "");
      }, null);

    const searchDistrictCenter = async (keywordOrAdcode) =>
      withSearchTimeout((resolve) => {
        const term = String(keywordOrAdcode || "").trim();
        if (!districtSearchService || !term) {
          resolve(null);
          return;
        }
        districtSearchService.search(term, (status, result) => {
          if (status !== "complete" || !result || !Array.isArray(result.districtList)) {
            resolve(null);
            return;
          }
          const candidate = result.districtList.find(
            (item) => item && parseTipLocation({ location: item.center })
          );
          if (!candidate) {
            resolve(null);
            return;
          }
          const center = parseTipLocation({ location: candidate.center });
          if (!center) {
            resolve(null);
            return;
          }
          resolve({
            lng: Number(center[0]),
            lat: Number(center[1]),
            label: String(candidate.name || term).trim(),
          });
        });
      }, null);

    const buildAdcodeCandidates = (rawAdcode) => {
      const code = String(rawAdcode || "").trim();
      if (!/^\d{2,12}$/.test(code)) return [];
      const out = [];
      const push = (value) => {
        const text = String(value || "").trim();
        if (!text || out.includes(text)) return;
        out.push(text);
      };
      push(code);
      if (code.length >= 9) push(code.slice(0, 6));
      if (code.length >= 6) push(code.slice(0, 6));
      if (code.length >= 4) push(code.slice(0, 4));
      if (code.length >= 2) push(code.slice(0, 2));
      return out;
    };

    const resolveCenterFromBackend = async (payload = {}) => {
      const params = new URLSearchParams();
      const adcode = String(payload.adcode || "").trim();
      const name = String(payload.name || "").trim();
      const district = String(payload.district || "").trim();
      const phrase = String(payload.phrase || "").trim();
      const keyword = String(payload.keyword || "").trim();
      const includeGeometry = payload.includeGeometry === true;
      if (adcode) params.set("adcode", adcode);
      if (name) params.set("name", name);
      if (district) params.set("district", district);
      if (phrase) params.set("phrase", phrase);
      if (keyword) params.set("q", keyword);
      if (includeGeometry) params.set("geometry", "1");
      if (!params.toString()) return null;

      const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
      const timeoutId = window.setTimeout(() => {
        if (controller) controller.abort();
      }, Math.max(1800, BACKEND_SEARCH_TIMEOUT_MS));
      try {
        const resp = await fetch(`/api/gis/location-center/?${params.toString()}`, {
          method: "GET",
          headers: { Accept: "application/json" },
          credentials: "same-origin",
          signal: controller ? controller.signal : undefined,
        });
        if (!resp.ok) return null;
        const body = await resp.json();
        if (!body || !body.ok) return null;
        const center = parseTipLocation({ location: body.location });
        if (!center) return null;
        return {
          lng: Number(center[0]),
          lat: Number(center[1]),
          label: String(body.name || phrase || keyword || name || "").trim(),
          source: String(body.source || "backend_center"),
          boundaryPaths: Array.isArray(body.boundary_paths) ? body.boundary_paths : [],
          boundaryAdcode: String(body.boundary_adcode || "").trim(),
        };
      } catch (error) {
        return null;
      } finally {
        window.clearTimeout(timeoutId);
      }
    };

    const isAdministrativeMetaAddress = (value) => {
      const text = String(value || "").trim();
      if (!text) return false;
      if (text.startsWith("行政区(")) return true;
      if (/^\?+$/.test(text)) return true;
      if (/^\?+\(.+\)$/.test(text)) return true;
      if (/\((province|city|district|town)\)$/i.test(text)) return true;
      return false;
    };

    const isLikelyAdministrativeKeyword = (value) => {
      const text = String(value || "").trim();
      if (!text) return false;
      if (text.length <= 4) return true;
      return /[省市区县乡镇街道旗盟州自治区特别行政区]/.test(text);
    };

    const isDetailedAddressKeyword = (value) => {
      const text = String(value || "").trim();
      if (!text) return false;
      return /(\d+号|\d+弄|路|街|巷|大道|小区|花园|广场|大厦|中心|公寓|产业园|学院|大学|中学|小学|医院|写字楼)/.test(
        text
      );
    };

    const CHINA_REGION_PREFIXES = [
      "北京",
      "天津",
      "上海",
      "重庆",
      "河北",
      "山西",
      "辽宁",
      "吉林",
      "黑龙江",
      "江苏",
      "浙江",
      "安徽",
      "福建",
      "江西",
      "山东",
      "河南",
      "湖北",
      "湖南",
      "广东",
      "海南",
      "四川",
      "贵州",
      "云南",
      "陕西",
      "甘肃",
      "青海",
      "台湾",
      "内蒙古",
      "广西",
      "西藏",
      "宁夏",
      "新疆",
      "香港",
      "澳门",
    ];

    const extractSearchFragments = (value) => {
      const raw = String(value || "").trim();
      if (!raw) return [];
      const withSpaces = raw
        .replace(/[，,。;；:：·•'"“”‘’、/\\()（）【】[\]{}<>]/g, " ")
        .replace(
          /(特别行政区|自治区|自治州|地区|盟|省|市|区|县|旗|镇|乡|街道|社区|村|路|街|巷|大道|号|弄|栋|楼|单元|室|广场|大厦|中心|花园|小区)/g,
          " "
        )
        .replace(/\s+/g, " ")
        .trim();
      if (!withSpaces) return [];
      const out = [];
      const seen = new Set();
      withSpaces.split(" ").forEach((part) => {
        const text = String(part || "").trim();
        if (!text || text.length < 2) return;
        if (/^\d+$/.test(text)) return;
        const token = normalizeKeyword(text);
        if (!token || seen.has(token)) return;
        seen.add(token);
        out.push(text);
      });
      return out.slice(-8);
    };

    const expandSearchFragments = (fragments) => {
      const out = [];
      const seen = new Set();
      const push = (value) => {
        const text = String(value || "").trim();
        if (!text || text.length < 2) return;
        const token = normalizeKeyword(text);
        if (!token || seen.has(token)) return;
        seen.add(token);
        out.push(text);
      };
      (Array.isArray(fragments) ? fragments : []).forEach((fragment) => {
        const text = String(fragment || "").trim();
        if (!text) return;
        push(text);
        CHINA_REGION_PREFIXES.forEach((prefix) => {
          if (text.startsWith(prefix) && text.length > prefix.length) {
            push(prefix);
            push(text.slice(prefix.length));
          }
        });
      });
      return out.slice(-12);
    };

    const getKeywordFragments = (keyword) => expandSearchFragments(extractSearchFragments(keyword));

    const extractLikelyCityHints = (value) => {
      const text = String(value || "").trim();
      if (!text) return [];
      const out = [];
      const seen = new Set();
      const push = (raw) => {
        const item = String(raw || "").trim();
        if (!item) return;
        const token = normalizeKeyword(item);
        if (!token || seen.has(token)) return;
        seen.add(token);
        out.push(item);
      };

      const cityMatches = String(text).match(/[\u4e00-\u9fa5]{2,16}市/g) || [];
      cityMatches.forEach((city) => {
        push(city);
        push(city.replace(/市$/, ""));
      });

      const countyMatches = String(text).match(/[\u4e00-\u9fa5]{2,16}(?:区|县|旗|州|盟)/g) || [];
      countyMatches.forEach((area) => push(area));

      const fragments = getKeywordFragments(text);
      if (fragments.length) {
        push(fragments[0]);
      }
      return out.slice(0, 4);
    };

    const countFragmentHits = (text, fragments) => {
      const token = normalizeKeyword(text);
      if (!token || !Array.isArray(fragments) || !fragments.length) return 0;
      let hits = 0;
      fragments.forEach((fragment) => {
        const part = normalizeKeyword(fragment);
        if (part && token.includes(part)) hits += 1;
      });
      return hits;
    };

    const isGeocodePreciseEnough = (keyword, geocode, variant = "") => {
      if (!geocode) return false;
      const labelText = [geocode.label, variant].filter((part) => !!part).join(" ");
      const fragments = getKeywordFragments(keyword);
      if (!fragments.length) return true;
      const hits = countFragmentHits(labelText, fragments);
      if (!isDetailedAddressKeyword(keyword)) {
        return hits >= 1;
      }
      const tail = fragments[fragments.length - 1] || "";
      if (tail && !normalizeKeyword(labelText).includes(normalizeKeyword(tail))) {
        return false;
      }
      return hits >= Math.min(2, fragments.length);
    };

    const isBroadAdministrativeTip = (tip) => {
      if (!tip) return false;
      const name = String(tip.name || "").trim();
      const level = String(tip.level || "").trim().toLowerCase();
      if (!name && !level) return true;
      if (["province", "city"].includes(level)) return true;
      if (/(省|自治区|特别行政区)$/.test(name)) return true;
      if (/市$/.test(name) && !/(路|街|巷|号|镇|乡|街道|村|社区)$/.test(name)) return true;
      return false;
    };

    const isStreetTownVillageTip = (tip) => {
      if (!tip) return false;
      const level = String(tip.level || "").trim().toLowerCase();
      if (["street", "town", "village"].includes(level)) return true;
      const name = String(tip.name || "").trim();
      return /(街道|镇|乡|村|社区)$/.test(name);
    };

    const isApproximateAdministrativeSource = (tip) =>
      /^(district|web_district|offline_admin|local|national)$/.test(
        String((tip || {}).source || "")
          .trim()
          .toLowerCase()
      );

    const shouldGeocodeBeforeTipCenter = (tip, keyword = "") => {
      if (!tip) return false;
      if (isDetailedAddressKeyword(keyword)) return true;
      return isStreetTownVillageTip(tip) && isApproximateAdministrativeSource(tip);
    };

    const isTipPreciseForDetailedKeyword = (keyword, tip) => {
      if (!tip) return false;
      const hasLocation = Boolean(parseTipLocation(tip));
      if (!hasLocation) return false;
      if (isBroadAdministrativeTip(tip)) return false;

      const text = [tip.name, tip.district, tip.address].filter((part) => !!part).join(" ");
      const fragments = getKeywordFragments(keyword);
      const hits = countFragmentHits(text, fragments);
      const finePattern =
        /(路|街|巷|号|弄|村|社区|小区|花园|广场|大厦|中心|园|学院|大学|医院|写字楼|地铁|站|门)/;
      const source = String(tip.source || "").trim().toLowerCase();
      const sourcePrecise = /^(poi|web_place_text|auto|geocode|web_geocode)$/.test(source);
      if (sourcePrecise && hits >= 1) return true;
      if (finePattern.test(String(tip.name || "") + String(tip.address || "")) && hits >= 1) return true;
      if (!fragments.length) return true;
      return hits >= Math.min(2, fragments.length);
    };

    const filterDetailedKeywordTips = (keyword, tips) => {
      const list = Array.isArray(tips) ? tips.filter((tip) => !!tip) : [];
      if (!list.length) return [];
      if (!isDetailedAddressKeyword(keyword)) return list;
      const scored = list.map((tip) => ({ tip, score: scoreTipForKeyword(keyword, tip) }));
      const strong = scored
        .filter((item) => isTipPreciseForDetailedKeyword(keyword, item.tip) || item.score >= 60)
        .sort((a, b) => b.score - a.score)
        .map((item) => item.tip);
      if (strong.length) return strong;
      const fallback = scored
        .filter((item) => !isBroadAdministrativeTip(item.tip) && item.score >= -90)
        .sort((a, b) => b.score - a.score)
        .map((item) => item.tip);
      return fallback.length ? fallback : list;
    };

    const sourceLocateWeight = (source) =>
      ({
        poi_city_hint: 128,
        poi: 120,
        web_place_text: 110,
        auto: 96,
        web_inputtips: 92,
        web_geocode: 85,
        geocode: 82,
        device: 70,
        web_district: 64,
        district: 58,
        local: 44,
        national: 42,
        offline_admin: 36,
      }[String(source || "").trim()] || 30);

    const searchAutoCompleteTips = async (keyword) =>
      withSearchTimeout((resolve) => {
        if (!autoCompleteService || !keyword) {
          resolve([]);
          return;
        }
        autoCompleteService.search(keyword, (status, result) => {
          if (status !== "complete" || !result || !Array.isArray(result.tips)) {
            resolve([]);
            return;
          }
          const tips = result.tips
            .filter((tip) => tip && (tip.name || tip.district || tip.address || tip.location))
            .map((tip) =>
              normalizeHint({
                name: sanitizeHintText(tip.name || ""),
                district: normalizeHintDistrictText(tip.district || ""),
                address: normalizeHintAddressText(tip.address || ""),
                location: tip.location || null,
                adcode: tip.adcode || "",
                source: "auto",
              })
            )
            .filter((tip) => tip && (tip.name || tip.district || tip.address || tip.location));
          resolve(tips.slice(0, 20));
        });
      }, []);

    const searchPlacePois = async (keyword, options = {}) =>
      withSearchTimeout((resolve) => {
        if ((!placeSearchServiceGlobal && !placeSearchServiceCityHint) || !keyword) {
          resolve([]);
          return;
        }
        const cityHint = String(options.city || "").trim();
        const service = cityHint ? placeSearchServiceCityHint : placeSearchServiceGlobal;
        if (!service) {
          resolve([]);
          return;
        }
        if (typeof service.setCity === "function") {
          service.setCity(cityHint || "");
        }
        if (typeof service.setCityLimit === "function") {
          service.setCityLimit(Boolean(cityHint));
        }
        service.search(keyword, (status, result) => {
          if (
            status !== "complete" ||
            !result ||
            !result.poiList ||
            !Array.isArray(result.poiList.pois)
          ) {
            resolve([]);
            return;
          }
          const pois = result.poiList.pois
            .filter((poi) => poi && (poi.name || poi.location))
            .map((poi) =>
              normalizeHint({
                name: sanitizeHintText(poi.name || ""),
                district: normalizeHintDistrictText(
                  [poi.pname, poi.cityname, poi.adname].filter((part) => !!part).join("") ||
                    poi.district ||
                    ""
                ),
                address: normalizeHintAddressText(poi.address || poi.type || ""),
                location: poi.location || poi.lnglat || null,
                adcode: poi.adcode || "",
                source: cityHint ? "poi_city_hint" : "poi",
              })
            )
            .filter((tip) => tip && (tip.name || tip.district || tip.address || tip.location));
          resolve(pois.slice(0, 20));
        });
      }, []);

    const searchDistrictTips = async (keyword) =>
      withSearchTimeout((resolve) => {
        if (!districtSearchService || !keyword) {
          resolve([]);
          return;
        }
        districtSearchService.search(keyword, (status, result) => {
          if (status !== "complete" || !result || !Array.isArray(result.districtList)) {
            resolve([]);
            return;
          }
          const tips = result.districtList
            .filter((item) => item && (item.name || item.center))
            .map((item) =>
              normalizeHint({
                name: sanitizeHintText(item.name || ""),
                district: normalizeHintDistrictText(
                  [item.province, item.city].filter((part) => !!part).join("")
                ),
                address: normalizeHintAddressText(
                  item.level ? `行政区(${item.level})` : "行政区",
                  item.level || ""
                ),
                location: item.center || null,
                adcode: item.adcode || "",
                source: "district",
                level: item.level || "",
              })
            )
            .filter((tip) => tip && (tip.name || tip.district || tip.address || tip.location));
          resolve(tips.slice(0, 20));
        });
      }, []);

    const mergeSearchTips = (tipsA, tipsB, options = {}) => {
      const maxItems = Math.max(1, Math.floor(Number(options.limit) || MAX_SUGGESTION_COUNT));
      const merged = [];
      const seen = new Set();
      const combined = [...(tipsA || []), ...(tipsB || [])];
      for (const tip of combined) {
        if (!tip) continue;
        const key = [tip.name, tip.district, tip.address]
          .map((part) => String(part || "").trim().toLowerCase())
          .join("|");
        if (seen.has(key)) continue;
        seen.add(key);
        merged.push(tip);
        if (merged.length >= maxItems) break;
      }
      return merged;
    };

    const searchLocalTips = (keyword) => {
      const variants = buildSearchKeywordVariants(keyword);
      const tokens = variants.map((item) => normalizeKeyword(item)).filter((item) => !!item);
      if (!tokens.length) return [];
      const normalized = tokens[0];
      const detailedKeyword = isDetailedAddressKeyword(keyword);
      const fragments = getKeywordFragments(keyword);
      const matchesKeywordToken = (tipToken) => {
        const text = String(tipToken || "");
        if (!text) return false;
        return tokens.some((token) => text.includes(token) || token.includes(text));
      };
      const passDetailedGate = (tip) => {
        if (!detailedKeyword) return true;
        const text = [tip && tip.name ? tip.name : "", tip && tip.district ? tip.district : "", tip && tip.address ? tip.address : ""]
          .filter((part) => !!part)
          .join(" ");
        const hits = countFragmentHits(text, fragments);
        if (hits <= 0) return false;
        if (isBroadAdministrativeTip(tip) && hits < 2) return false;
        return true;
      };

      const staticMatches = LOCAL_GEO_HINTS_INDEX.filter(
        (tip) => matchesKeywordToken(tip.searchToken) && passDetailedGate(tip)
      );
      const nationalMatches = (nationalAdminHints || []).filter(
        (tip) => matchesKeywordToken(tip.searchToken) && passDetailedGate(tip)
      );
      const localMatches = mergeSearchTips(staticMatches, nationalMatches);

      const deviceMatches = (items || [])
        .filter(
          (item) =>
            Number.isFinite(Number(item.longitude)) &&
            Number.isFinite(Number(item.latitude)) &&
            tokens.some((token) =>
              normalizeKeyword(
                [item.name, item.device_id, item.region__name, item.police_type__name].join("")
              ).includes(token)
            )
        )
        .map((item) => ({
          name: item.name || item.device_id || "设备点位",
          district: item.region__name || "",
          address: item.device_id ? `设备 ${item.device_id}` : "设备点位",
          location: [Number(item.longitude), Number(item.latitude)],
          source: "device",
        }))
        .filter((tip) => passDetailedGate(tip));

      return mergeSearchTips(localMatches, deviceMatches);
    };

    const searchTipsByKeyword = async (keyword, seedTips = [], pluginServicesReady = true) => {
      const keywordVariants = buildSearchKeywordVariants(keyword);
      const detailedKeyword = isDetailedAddressKeyword(keyword);
      const backendMergedTips = [];
      let backendMessage = "";
      let backendHasMore = false;
      let backendPage = 1;
      let backendLimit = suggestionPager.limit;
      let backendProvider = "";
      let backendFallback = "";
      let backendErrorCode = "";

      for (let idx = 0; idx < keywordVariants.length; idx += 1) {
        const variant = keywordVariants[idx];
        const backendResult = await searchBackendTips(variant, {
          page: 1,
          limit: suggestionPager.limit,
        });
        if (!backendMessage) {
          backendMessage = String(backendResult.message || "").trim();
        }
        if (!backendProvider) backendProvider = String(backendResult.provider || "").trim();
        if (!backendFallback) backendFallback = String(backendResult.fallback || "").trim();
        if (!backendErrorCode) backendErrorCode = String(backendResult.errorCode || "").trim();
        const backendTips = backendResult.tips || [];
        if (backendTips.length) {
          const mergedTips = mergeSearchTips(backendMergedTips, backendTips, {
            limit: MAX_SUGGESTION_COUNT,
          });
          backendMergedTips.length = 0;
          backendMergedTips.push(...mergedTips);
          if (idx === 0) {
            backendHasMore = Boolean(backendResult.hasMore);
            backendPage = Number(backendResult.page) || 1;
            backendLimit = Number(backendResult.limit) || suggestionPager.limit;
          }
          if (backendMergedTips.length >= suggestionPager.limit || idx >= (detailedKeyword ? 5 : 2)) {
            break;
          }
        }
      }
      const isBackendFallback =
        backendProvider.includes("offline_admin") ||
        backendFallback === "offline_admin_index" ||
        ["10005", "INVALID_USER_IP", "USERKEY_PLAT_NOMATCH"].includes(
          String(backendErrorCode || "").trim().toUpperCase()
        );

      if (!pluginServicesReady) {
        return {
          tips: mergeSearchTips(seedTips, backendMergedTips),
          backendMessage,
          backendHasMore,
          backendPage,
          backendLimit,
          backendProvider,
          backendFallback,
          backendErrorCode,
          backendFallbackMode: isBackendFallback,
        };
      }

      let merged = mergeSearchTips(seedTips, backendMergedTips);
      const pluginVariants = keywordVariants.length ? keywordVariants.slice(0, 6) : [keyword];
      for (const variant of pluginVariants) {
        const cityHints = extractLikelyCityHints(variant || keyword);
        const hintedCity = cityHints.length ? cityHints[0] : "";
        const [autoTips, poiTipsHinted, poiTipsGlobal, districtTips, geocode] = await Promise.all([
          searchAutoCompleteTips(variant),
          searchPlacePois(variant, { city: hintedCity }),
          searchPlacePois(variant),
          searchDistrictTips(variant),
          geocodeKeyword(variant),
        ]);
        const poiTips = mergeSearchTips(poiTipsHinted, poiTipsGlobal, { limit: MAX_SUGGESTION_COUNT });

        merged = mergeSearchTips(
          merged,
          mergeSearchTips(autoTips, mergeSearchTips(poiTips, districtTips), {
            limit: MAX_SUGGESTION_COUNT,
          }),
          { limit: MAX_SUGGESTION_COUNT }
        );
        if (geocode && Number.isFinite(geocode.lng) && Number.isFinite(geocode.lat)) {
          merged = mergeSearchTips(
            merged,
            [
              {
                name: variant,
                district: geocode.label || "",
                address: "地理编码结果",
                location: { lng: geocode.lng, lat: geocode.lat },
                source: "geocode",
              },
            ],
            { limit: MAX_SUGGESTION_COUNT }
          );
        }
        if (merged.length >= MAX_SUGGESTION_COUNT) break;
      }

      if (detailedKeyword && isBackendFallback && Array.isArray(merged) && merged.length) {
        const preciseSourceSet = new Set([
          "poi",
          "poi_city_hint",
          "web_place_text",
          "auto",
          "geocode",
          "web_geocode",
          "device",
        ]);
        const hasPreciseCandidates = merged.some((tip) =>
          preciseSourceSet.has(String((tip && tip.source) || "").trim().toLowerCase())
        );
        if (hasPreciseCandidates) {
          merged = merged.filter((tip) => {
            const sourceKey = String((tip && tip.source) || "").trim().toLowerCase();
            if (preciseSourceSet.has(sourceKey)) return true;
            return isTipPreciseForDetailedKeyword(keyword, tip);
          });
        }
      }

      return {
        tips: merged,
        backendMessage,
        backendHasMore,
        backendPage,
        backendLimit,
        backendProvider,
        backendFallback,
        backendErrorCode,
        backendFallbackMode: isBackendFallback,
      };
    };

    const scoreTipForKeyword = (keyword, tip) => {
      if (!tip) return -100000;
      const keywordText = String(keyword || "").trim();
      const kw = normalizeKeyword(keyword);
      const detailed = isDetailedAddressKeyword(keyword);
      const fragments = getKeywordFragments(keyword);
      const tailFragment = fragments.length
        ? normalizeKeyword(fragments[fragments.length - 1] || "")
        : "";
      const cityHints = extractLikelyCityHints(keywordText);
      const requireFineLocate = /(路|街|巷|号|弄|小区|花园|广场|大厦|中心|园|学院|大学|医院)/.test(keywordText);
      const nameToken = normalizeKeyword(tip.name || "");
      const token = normalizeKeyword([tip.name, tip.district, tip.address].join(""));
      const districtToken = normalizeKeyword(tip.district || "");
      const tipName = String(tip.name || "").trim();
      let score = 0;
      if (kw && nameToken && nameToken === kw) score += 120;
      if (kw && token && token === kw) score += 100;
      if (kw && token && token.includes(kw)) score += 60;
      if (kw && nameToken && kw.includes(nameToken)) score += 40;
      if (kw && nameToken && nameToken.includes(kw)) score += 30;
      const fragmentHits = countFragmentHits([tip.name, tip.district, tip.address].join(" "), fragments);
      if (fragmentHits > 0) score += fragmentHits * (detailed ? 85 : 42);
      const hasLocation = Boolean(parseTipLocation(tip));
      if (hasLocation) score += detailed ? 130 : 40;
      if (String(tip.adcode || "").trim()) score += 12;
      score += sourceLocateWeight(tip.source);
      if (detailed && fragments.length) {
        if (fragmentHits === 0) score -= 220;
        else if (fragmentHits === 1 && fragments.length >= 3) score -= 80;
      }
      if (detailed && isAdministrativeMetaAddress(tip.address)) score -= 80;
      if (detailed && !hasLocation) score -= 56;
      if (detailed && isBroadAdministrativeTip(tip)) score -= 140;
      if (detailed && !isTipPreciseForDetailedKeyword(keyword, tip)) score -= 180;
      if (tailFragment) {
        if (token.includes(tailFragment)) {
          score += detailed ? 145 : 36;
        } else if (detailed) {
          score -= 150;
        }
      }
      if (detailed && cityHints.length) {
        const hasCityHit = cityHints.some((city) => {
          const cityToken = normalizeKeyword(city);
          return !!cityToken && districtToken.includes(cityToken);
        });
        if (hasCityHit) score += 72;
        else score -= 86;
      }
      if (
        detailed &&
        /^(local|national|offline_admin)$/.test(String(tip.source || "").trim().toLowerCase()) &&
        !/(路|街|巷|号|弄|镇|乡|街道|村|社区|小区|花园|广场|大厦|中心|园)/.test(
          `${String(tip.name || "").trim()}${String(tip.address || "").trim()}`
        )
      ) {
        score -= 130;
      }
      if (requireFineLocate && /市$/.test(tipName) && !/(路|街|巷|号|镇|乡|街道|村|社区)$/.test(tipName)) {
        score -= 120;
      }
      if (!detailed && tip.source === "offline_admin") score += 20;
      if (tip.source === "geocode" || tip.source === "web_geocode") score += 16;
      return score;
    };

    const rankTipsForKeyword = (keyword, tips, maxCount = MAX_SUGGESTION_COUNT) => {
      const list = Array.isArray(tips) ? tips.filter((tip) => !!tip) : [];
      if (!list.length) return [];
      const scored = list.map((tip, idx) => ({
        tip,
        idx,
        score: scoreTipForKeyword(keyword, tip),
      }));
      scored.sort((a, b) => {
        if (b.score !== a.score) return b.score - a.score;
        const aName = String((a.tip || {}).name || "");
        const bName = String((b.tip || {}).name || "");
        if (aName.length !== bName.length) return aName.length - bName.length;
        return a.idx - b.idx;
      });
      return scored.slice(0, Math.max(1, maxCount)).map((row) => row.tip);
    };

    const pickBestTipForKeyword = (keyword, tips) => {
      const ranked = rankTipsForKeyword(keyword, tips, 1);
      return ranked.length ? ranked[0] : null;
    };

    const locateFromTip = async (tip, options = {}) => {
      if (!tip) return false;
      const requestId = ++locateRequestSeq;
      const keywordText = String(options.keyword || "").trim();
      const forceCenter = options.forceCenter === true;
      const preferPreciseCenter = forceCenter || shouldGeocodeBeforeTipCenter(tip, keywordText);
      const detailedStrict = isDetailedAddressKeyword(keywordText);
      const tipPrecise = detailedStrict ? isTipPreciseForDetailedKeyword(keywordText, tip) : true;

      const adcode = String(tip.adcode || "").trim();
      const label = String(tip.name || tip.district || "搜索地点").trim();
      const addressText = String(tip.address || "").trim();
      const candidates = [];
      const seenCandidate = new Set();
      const pushCandidate = (value) => {
        const query = String(value || "").trim();
        if (!query) return;
        const token = normalizeKeyword(query);
        if (!token || seenCandidate.has(token)) return;
        seenCandidate.add(token);
        candidates.push(query);
      };

      const districtAndName = [tip.district, tip.name].filter((part) => !!part).join("");
      pushCandidate(districtAndName);
      pushCandidate(tip.name);
      pushCandidate(tip.district);
      if (addressText && !isAdministrativeMetaAddress(addressText)) {
        pushCandidate([tip.district, tip.name, addressText].filter((part) => !!part).join(""));
      }
      pushCandidate(keywordText);
      buildSearchKeywordVariants(keywordText).forEach((variant) => pushCandidate(variant));

      if (preferPreciseCenter) {
        for (const query of candidates.slice(0, 10)) {
          const geocode = await geocodeKeyword(query);
          if (!geocode || !Number.isFinite(geocode.lng) || !Number.isFinite(geocode.lat)) continue;
          if (!isGeocodePreciseEnough(keywordText || query, geocode, query)) continue;
          focusLocation(geocode.lng, geocode.lat, geocode.label || label || query, { centerFix: true });
          hideSearchSuggestions();
          return true;
        }
      }

      const location = parseTipLocation(tip);
      if (location && (!detailedStrict || tipPrecise)) {
        focusLocation(location[0], location[1], label || "搜索地点", { centerFix: true });
        hideSearchSuggestions();
        Promise.resolve()
          .then(async () => {
            const backendBoundary = await resolveCenterFromBackend({
              adcode: String(tip.adcode || "").trim(),
              name: tip.name,
              district: tip.district,
              phrase: [tip.district, tip.name].filter((part) => !!part).join(""),
              includeGeometry: true,
            });
            if (requestId !== locateRequestSeq) return;
            if (
              backendBoundary &&
              Array.isArray(backendBoundary.boundaryPaths) &&
              backendBoundary.boundaryPaths.length
            ) {
              drawSearchBoundary(backendBoundary.boundaryPaths, { fitView: false });
            }
          })
          .catch(() => {});
        return true;
      }

      for (const query of candidates) {
        const geocode = await geocodeKeyword(query);
        if (geocode && Number.isFinite(geocode.lng) && Number.isFinite(geocode.lat)) {
          if (preferPreciseCenter && !isGeocodePreciseEnough(keywordText || query, geocode, query)) {
            continue;
          }
          focusLocation(geocode.lng, geocode.lat, geocode.label || label || query, { centerFix: true });
          hideSearchSuggestions();
          return true;
        }
      }

      if (!detailedStrict || tipPrecise) {
        const adcodeCandidates = buildAdcodeCandidates(adcode);
        for (const adcodeCandidate of adcodeCandidates) {
          const districtCenterByCode = await searchDistrictCenter(adcodeCandidate);
          if (districtCenterByCode) {
            focusLocation(
              districtCenterByCode.lng,
              districtCenterByCode.lat,
              districtCenterByCode.label || label || "搜索地点",
              { centerFix: true }
            );
            hideSearchSuggestions();
            Promise.resolve()
              .then(async () => {
                const backendBoundary = await resolveCenterFromBackend({
                  adcode: adcodeCandidate,
                  name: tip.name,
                  district: tip.district,
                  phrase: [tip.district, tip.name].filter((part) => !!part).join(""),
                  includeGeometry: true,
                });
                if (requestId !== locateRequestSeq) return;
                if (
                  backendBoundary &&
                  Array.isArray(backendBoundary.boundaryPaths) &&
                  backendBoundary.boundaryPaths.length
                ) {
                  drawSearchBoundary(backendBoundary.boundaryPaths, { fitView: false });
                }
              })
              .catch(() => {});
            return true;
          }
        }
      }

      if (!detailedStrict || tipPrecise) {
        const directPhrase = [tip.district, tip.name].filter((part) => !!part).join("");
        const backendCenter = await resolveCenterFromBackend({
          adcode,
          name: tip.name,
          district: tip.district,
          phrase: directPhrase,
          includeGeometry: true,
        });
        if (backendCenter) {
          const hasBoundary =
            Array.isArray(backendCenter.boundaryPaths) && backendCenter.boundaryPaths.length > 0;
          focusLocation(
            backendCenter.lng,
            backendCenter.lat,
            backendCenter.label || label || "搜索地点",
            { move: !hasBoundary, centerFix: true }
          );
          if (hasBoundary) {
            drawSearchBoundary(backendCenter.boundaryPaths, { fitView: !preferPreciseCenter });
          }
          hideSearchSuggestions();
          return true;
        }
      }

      if (!detailedStrict || tipPrecise) {
        for (const query of candidates) {
          const districtCenter = await searchDistrictCenter(query);
          if (districtCenter) {
            focusLocation(
              districtCenter.lng,
              districtCenter.lat,
              districtCenter.label || label || query,
              { centerFix: true }
            );
            hideSearchSuggestions();
            return true;
          }
        }
      }
      return false;
    };

    const buildPreciseQueryCandidates = (keyword, variants = []) => {
      const out = [];
      const seen = new Set();
      const push = (value) => {
        const text = String(value || "").trim();
        if (!text) return;
        const token = normalizeKeyword(text);
        if (!token || seen.has(token)) return;
        seen.add(token);
        out.push(text);
      };
      push(keyword);
      (Array.isArray(variants) ? variants : []).forEach((variant) => push(variant));
      const fragments = getKeywordFragments(keyword);
      if (fragments.length) {
        push(fragments.join(""));
        push(fragments.join(" "));
      }
      if (fragments.length >= 2) {
        push(`${fragments[0]}${fragments[fragments.length - 1]}`);
        push(`${fragments[0]} ${fragments[fragments.length - 1]}`);
        push(`${fragments[Math.max(0, fragments.length - 2)]}${fragments[fragments.length - 1]}`);
        push(
          `${fragments[Math.max(0, fragments.length - 2)]} ${fragments[fragments.length - 1]}`
        );
      }
      return out.slice(0, 12);
    };

    const detectHomonymConflict = (keyword, tips) => {
      const list = Array.isArray(tips) ? tips.filter((tip) => !!tip) : [];
      if (list.length < 2) return null;
      const fragments = getKeywordFragments(keyword);
      const groups = new Map();
      list.slice(0, 12).forEach((tip) => {
        const name = String((tip || {}).name || "").trim();
        if (!name) return;
        const key = normalizeKeyword(name);
        if (!key) return;
        const bucket = groups.get(key) || [];
        bucket.push(tip);
        groups.set(key, bucket);
      });
      let best = null;
      groups.forEach((bucket, key) => {
        if (!Array.isArray(bucket) || bucket.length < 2) return;
        const districts = new Set(
          bucket
            .map((tip) => normalizeKeyword(String((tip || {}).district || "")))
            .filter((token) => !!token)
        );
        if (districts.size < 2) return;
        const hitScore = bucket.reduce((sum, tip) => {
          const text = [tip.name, tip.district, tip.address].filter((part) => !!part).join(" ");
          return sum + countFragmentHits(text, fragments);
        }, 0);
        const entry = {
          key,
          name: String((bucket[0] || {}).name || "").trim() || "同名地点",
          items: bucket.slice(0, 6),
          districtCount: districts.size,
          hitScore,
        };
        if (!best) {
          best = entry;
          return;
        }
        if (entry.hitScore > best.hitScore) {
          best = entry;
          return;
        }
        if (entry.hitScore === best.hitScore && entry.items.length > best.items.length) {
          best = entry;
        }
      });
      return best;
    };

    const tryLocateByPrecisePoi = async (keyword, variants = []) => {
      if (!isDetailedAddressKeyword(keyword)) return false;
      const queries = buildPreciseQueryCandidates(keyword, variants);
      const cityHints = extractLikelyCityHints(keyword);
      for (const query of queries) {
        const cityCandidates = cityHints.length ? [...cityHints, ""] : [""];
        for (const city of cityCandidates) {
          const poiTips = await searchPlacePois(query, { city });
          if (!Array.isArray(poiTips) || !poiTips.length) continue;
          const rankedPois = rankTipsForKeyword(keyword, poiTips, 10);
          for (const tip of rankedPois) {
            if (!isTipPreciseForDetailedKeyword(keyword, tip)) continue;
            const pos = parseTipLocation(tip);
            if (!pos) continue;
            focusLocation(pos[0], pos[1], String(tip.name || query).trim() || query, {
              centerFix: true,
            });
            hideSearchSuggestions();
            return true;
          }
        }
      }
      return false;
    };

    const locateByKeyword = async (rawKeyword, options = {}) => {
      const keyword = String(rawKeyword || "").trim();
      if (!keyword) {
        hideSearchSuggestions();
        return false;
      }
      const skipConflictPrompt = options && options.skipConflictPrompt === true;
      const keywordVariants = buildSearchKeywordVariants(keyword);
      const ready = await ensureSearchPlugins();
      const detailedKeyword = isDetailedAddressKeyword(keyword);

      let localTips = searchLocalTips(keyword);
      if (!localTips.length && !nationalAdminHints.length) {
        await Promise.race([
          ensureNationalAdminHints(),
          new Promise((resolve) => window.setTimeout(resolve, 520)),
        ]);
        localTips = searchLocalTips(keyword);
      }

      if (localTips.length) {
        const rankedLocalTips = rankTipsForKeyword(keyword, localTips);
        suggestionTips = rankedLocalTips;
        renderSearchSuggestions(rankedLocalTips, { showLoadMore: false, keepActive: true });
      } else {
        showSuggestionMessage("检索中...");
      }

      const searchResult = await searchTipsByKeyword(keyword, localTips, ready);
      const tips = Array.isArray(searchResult.tips) ? searchResult.tips : [];
      const backendMessage = String(searchResult.backendMessage || "").trim();
      const backendFallbackMode = Boolean(searchResult.backendFallbackMode);
      suggestionPager.keyword = keyword;
      suggestionPager.page = Number(searchResult.backendPage) || 1;
      suggestionPager.limit = Number(searchResult.backendLimit) || BACKEND_SUGGESTION_PAGE_SIZE;
      suggestionPager.hasMore = Boolean(searchResult.backendHasMore);
      suggestionPager.loadingMore = false;
      const preciseQueries = buildPreciseQueryCandidates(keyword, keywordVariants);

      const tryDirectGeocodeByVariants = async () => {
        for (const variant of preciseQueries.slice(0, 10)) {
          const directGeocode = await geocodeKeyword(variant);
          if (!directGeocode || !Number.isFinite(directGeocode.lng) || !Number.isFinite(directGeocode.lat)) {
            continue;
          }
          if (detailedKeyword && !isGeocodePreciseEnough(keyword, directGeocode, variant)) {
            continue;
          }
          focusLocation(directGeocode.lng, directGeocode.lat, directGeocode.label || variant);
          hideSearchSuggestions();
          return true;
        }
        if (detailedKeyword) {
          const poiLocated = await tryLocateByPrecisePoi(keyword, preciseQueries);
          if (poiLocated) return true;
        }
        return false;
      };

      if (tips.length) {
        const rankedTips = rankTipsForKeyword(keyword, tips);
        const displayTips = detailedKeyword ? filterDetailedKeywordTips(keyword, rankedTips) : rankedTips;
        suggestionTips = displayTips;
        const conflict = detectHomonymConflict(keyword, displayTips);
        const conflictItems = conflict && Array.isArray(conflict.items) ? conflict.items : [];
        const finalDisplayTips =
          conflictItems.length > 0
            ? [
                ...conflictItems,
                ...displayTips.filter((tip) => !conflictItems.includes(tip)),
              ]
            : displayTips;
        suggestionTips = finalDisplayTips;
        renderSearchSuggestions(finalDisplayTips, {
          showLoadMore: suggestionPager.hasMore,
          footerMessage:
            conflictItems.length > 0
              ? `发现同名地点“${conflict.name}”(${conflict.districtCount}个地区)，请点击具体行政区`
              : "",
        });
        if (conflictItems.length > 0 && !skipConflictPrompt) {
          showLocationToast(
            `发现同名地点“${conflict.name}”，请从下拉列表选择具体地区后再定位`,
            "error"
          );
          return false;
        }
        let located = false;

        if (detailedKeyword) {
          located = await tryDirectGeocodeByVariants();
        }

        const orderedCandidates = detailedKeyword
          ? [
              ...finalDisplayTips.filter((tip) => isTipPreciseForDetailedKeyword(keyword, tip)),
              ...finalDisplayTips.filter((tip) => !isTipPreciseForDetailedKeyword(keyword, tip)),
            ]
          : finalDisplayTips;
        if (!located) {
          for (const candidate of orderedCandidates.slice(0, detailedKeyword ? 10 : 4)) {
            if (!candidate) continue;
            if (detailedKeyword && isBroadAdministrativeTip(candidate)) continue;
            located = await locateFromTip(candidate, { keyword, forceCenter: detailedKeyword });
            if (located) break;
          }
        }

        if (!located && detailedKeyword) {
          located = await tryDirectGeocodeByVariants();
        }
        if (located) return true;
      }

      if (ready) {
        if (!detailedKeyword && isLikelyAdministrativeKeyword(keyword)) {
          for (const variant of keywordVariants.slice(0, 3)) {
            const districtCenter = await searchDistrictCenter(variant);
            if (districtCenter) {
              focusLocation(
                districtCenter.lng,
                districtCenter.lat,
                districtCenter.label || variant
              );
              hideSearchSuggestions();
              return true;
            }
          }
        }

        if (await tryDirectGeocodeByVariants()) return true;

        if (!detailedKeyword && !isLikelyAdministrativeKeyword(keyword)) {
          for (const variant of keywordVariants.slice(0, 3)) {
            const districtCenter = await searchDistrictCenter(variant);
            if (districtCenter) {
              focusLocation(
                districtCenter.lng,
                districtCenter.lat,
                districtCenter.label || variant
              );
              hideSearchSuggestions();
              return true;
            }
          }
        }

        if (!detailedKeyword) {
          for (const variant of keywordVariants.slice(0, 3)) {
            const backendCenter = await resolveCenterFromBackend({ keyword: variant, includeGeometry: true });
            if (!backendCenter) continue;
            const hasBoundary =
              Array.isArray(backendCenter.boundaryPaths) && backendCenter.boundaryPaths.length > 0;
            focusLocation(
              backendCenter.lng,
              backendCenter.lat,
              backendCenter.label || variant,
              { move: !hasBoundary }
            );
            if (hasBoundary) {
              drawSearchBoundary(backendCenter.boundaryPaths, { fitView: true });
            }
            hideSearchSuggestions();
            return true;
          }
        }
      }

      if (!ready && !localTips.length) {
        showSuggestionMessage(backendMessage || "搜索服务加载失败，请稍后重试");
        showLocationToast(backendMessage || "搜索服务加载失败，请稍后重试", "error");
        return false;
      }

      if (backendFallbackMode && backendMessage) {
        showSuggestionMessage(`${backendMessage}，请先点“一键校验”修复高德 Key 再重试`);
        showLocationToast(`${backendMessage}，请先点“一键校验”修复高德 Key`, "error");
        return false;
      }

      showSuggestionMessage(backendMessage || "未检索到匹配地区，请尝试更具体关键词");
      showLocationToast(backendMessage || "未检索到匹配地区，请尝试更具体关键词", "error");
      return false;
    };

    const collapseAdminRepeatedSegments = (value) =>
      String(value || "")
        .trim()
        .replace(/((?:[^省市区县镇乡街道]{1,12})(?:省|市|区|县|镇|乡|街道))\1+/g, "$1")
        .replace(/(自治区|特别行政区)\1+/g, "$1")
        .trim();

    const buildSelectedTipText = (tip) => {
      const merged = [
        tip && tip.district ? normalizeHintDistrictText(tip.district) : "",
        tip && tip.name ? sanitizeHintText(tip.name) : "",
      ]
        .filter((part) => !!part)
        .join("");
      return collapseAdminRepeatedSegments(merged);
    };

    const selectSuggestionByIndex = async (idx) => {
      const index = Number(idx);
      if (!Number.isFinite(index) || index < 0) return false;
      const tip = suggestionTips[index];
      if (!tip) return false;
      setActiveSuggestionIndex(index, { scrollIntoView: false });
      const selectedText = buildSelectedTipText(tip);
      if (searchInput) {
        searchInput.value = selectedText || tip.name || "";
      }
      const located = await locateFromTip(tip, { keyword: selectedText || tip.name || "", forceCenter: true });
      if (located) {
        upsertRecentPlace(tip);
        return true;
      }
      const fallbackKeyword = selectedText || tip.name || "";
      const fallbackLocated = await locateByKeyword(fallbackKeyword, { skipConflictPrompt: true });
      if (fallbackLocated) {
        upsertRecentPlace(tip);
      }
      return fallbackLocated;
    };

    const fetchAndRenderSuggestions = async (rawKeyword) => {
      const keyword = String(rawKeyword || "").trim();
      suggestionSeq += 1;
      const currentSeq = suggestionSeq;
      if (!keyword) {
        hideSearchSuggestions();
        return;
      }
      suggestionPager.keyword = keyword;
      suggestionPager.page = 0;
      suggestionPager.hasMore = false;
      suggestionPager.loadingMore = false;

      let localTips = searchLocalTips(keyword);
      if (!localTips.length && !nationalAdminHints.length) {
        showSuggestionMessage("正在加载全国行政区索引...");
        await Promise.race([
          ensureNationalAdminHints(),
          new Promise((resolve) => window.setTimeout(resolve, 520)),
        ]);
        if (currentSeq !== suggestionSeq) return;
        localTips = searchLocalTips(keyword);
      }

      if (localTips.length) {
        const rankedLocalTips = rankTipsForKeyword(keyword, localTips);
        suggestionTips = rankedLocalTips;
        renderSearchSuggestions(rankedLocalTips, { showLoadMore: false });
      } else {
        showSuggestionMessage("检索中...");
      }

      const ready = await ensureSearchPlugins();
      const searchResult = await searchTipsByKeyword(keyword, localTips, ready);
      const tips = Array.isArray(searchResult.tips) ? searchResult.tips : [];
      const backendMessage = String(searchResult.backendMessage || "").trim();
      if (currentSeq !== suggestionSeq) return;
      suggestionPager.keyword = keyword;
      suggestionPager.page = Number(searchResult.backendPage) || 1;
      suggestionPager.limit = Number(searchResult.backendLimit) || BACKEND_SUGGESTION_PAGE_SIZE;
      suggestionPager.hasMore = Boolean(searchResult.backendHasMore);
      suggestionPager.loadingMore = false;
      const rankedTips = rankTipsForKeyword(keyword, tips);
      suggestionTips = isDetailedAddressKeyword(keyword)
        ? filterDetailedKeywordTips(keyword, rankedTips)
        : rankedTips;
      if (!tips.length) {
        if (!ready && !localTips.length) {
          showSuggestionMessage(backendMessage || "搜索服务加载失败，请稍后重试");
          return;
        }
        showSuggestionMessage(backendMessage || "暂无匹配地区");
        return;
      }
      renderSearchSuggestions(suggestionTips, { showLoadMore: suggestionPager.hasMore });
    };

    const loadMoreSuggestions = async () => {
      if (!suggestionPager.keyword || !suggestionPager.hasMore || suggestionPager.loadingMore) return;
      if (!Array.isArray(suggestionTips) || !suggestionTips.length) return;

      suggestionPager.loadingMore = true;
      renderSearchSuggestions(suggestionTips, {
        showLoadMore: true,
        loadingMore: true,
        keepActive: true,
      });

      const expectedKeyword = suggestionPager.keyword;
      const nextPage = Math.max(1, suggestionPager.page + 1);
      const backendResult = await searchBackendTips(expectedKeyword, {
        page: nextPage,
        limit: suggestionPager.limit,
      });
      if (expectedKeyword !== suggestionPager.keyword) return;

      suggestionPager.loadingMore = false;
      suggestionPager.page = Number(backendResult.page) || nextPage;
      suggestionPager.limit = Number(backendResult.limit) || suggestionPager.limit;
      suggestionPager.hasMore = Boolean(backendResult.hasMore);

      const extraTips = Array.isArray(backendResult.tips) ? backendResult.tips : [];
      if (extraTips.length) {
        suggestionTips = mergeSearchTips(suggestionTips, extraTips, {
          limit: MAX_SUGGESTION_COUNT,
        });
        const rankedTips = rankTipsForKeyword(expectedKeyword, suggestionTips);
        suggestionTips = isDetailedAddressKeyword(expectedKeyword)
          ? filterDetailedKeywordTips(expectedKeyword, rankedTips)
          : rankedTips;
        renderSearchSuggestions(suggestionTips, {
          showLoadMore: suggestionPager.hasMore,
          loadingMore: false,
          keepActive: true,
        });
        return;
      }

      const backendMessage = String(backendResult.message || "").trim();
      renderSearchSuggestions(suggestionTips, {
        showLoadMore: false,
        loadingMore: false,
        footerMessage: backendMessage || "没有更多结果",
        keepActive: true,
      });
    };

    const DEVICE_FOCUS_ZOOM = 17;
    const normalizeDeviceId = (value) => String(value || "").trim().toUpperCase();
    const focusDevicePosition = (position) => {
      if (!Array.isArray(position) || position.length < 2) return;
      if (typeof map.setZoomAndCenter === "function") {
        map.setZoomAndCenter(DEVICE_FOCUS_ZOOM, position);
      } else {
        map.setCenter(position);
        map.setZoom(DEVICE_FOCUS_ZOOM);
      }
    };

    const locateByInputKeyword = async (rawKeyword) => {
      if (!items.length) {
        await loadDevicesAndRender();
      }
      const keyword = normalizeDeviceId(rawKeyword);
      if (!keyword) {
        showLocationToast("请输入设备编号，如 CAM-001", "error");
        return false;
      }
      const target = items.find((item) => normalizeDeviceId(item.device_id) === keyword);
      if (!target) {
        showLocationToast(`未找到设备编号：${keyword}`, "error");
        return false;
      }
      const lon = Number(target.longitude);
      const lat = Number(target.latitude);
      if (!Number.isFinite(lon) || !Number.isFinite(lat)) {
        showLocationToast(`设备 ${keyword} 缺少坐标，无法定位`, "error");
        return false;
      }

      const marker = markerByDeviceId.get(keyword) || null;
      const position = [lon, lat];
      focusDevicePosition(position);
      if (marker) {
        if (!marker.getMap()) {
          marker.setMap(map);
        }
        infoWindow.setContent(buildInfoContent(target));
        infoWindow.open(map, marker.getPosition());
      } else {
        infoWindow.setContent(buildInfoContent(target));
        infoWindow.open(map, position);
      }
      // Keep marker anchored in center after info window opens.
      window.setTimeout(() => {
        focusDevicePosition(position);
      }, 40);
      showLocationToast(`已定位设备：${target.device_id || keyword}`, "success");
      return true;
    };

    if (searchInput && !searchInput.dataset.bound) {
      searchInput.dataset.bound = "1";
      searchInput.addEventListener("keydown", (event) => {
        if (event.key !== "Enter") return;
        event.preventDefault();
        void locateByInputKeyword(searchInput.value);
      });
    }

    if (searchBtn && !searchBtn.dataset.bound) {
      searchBtn.dataset.bound = "1";
      searchBtn.addEventListener("click", () => {
        void locateByInputKeyword(searchInput ? searchInput.value : "");
      });
    }

    const buildInfoContent = (item) => {
      const statusText = safeText(statusLabels[item.status] || item.status || "--");
      const streamUrl = sanitizeStreamUrl(item.stream_url);
      const streamLink = streamUrl
        ? `<div class="gis-info-line"><strong>视频流：</strong><a href="${escapeHtml(
            streamUrl
          )}" target="_blank" rel="noopener noreferrer">打开</a></div>`
        : "";
      const deviceParam = encodeURIComponent(item.device_id || "");
      return `
        <div class="gis-info">
          <div class="gis-info-title">${safeText(item.name || item.device_id || "设备", "设备")}</div>
          <div class="gis-info-line"><strong>编号：</strong>${safeText(item.device_id || "--")}</div>
          <div class="gis-info-line"><strong>辖区：</strong>${safeText(item.region__name || "--")}</div>
          <div class="gis-info-line"><strong>警种：</strong>${safeText(item.police_type__name || "--")}</div>
          <div class="gis-info-line"><strong>状态：</strong>${statusText}</div>
          ${streamLink}
          <div class="gis-info-actions">
            <a href="/devices/?device_id=${deviceParam}">查看预览</a>
            <a href="/alerts/?device_id=${deviceParam}">历史告警</a>
          </div>
        </div>
      `;
    };

    const makeLabelContent = (item, statusClass) =>
      `<span class="map-label ${statusClass}">${safeText(item.name || item.device_id || "设备", "设备")}</span>`;

    const syncDeviceFilterOptions = () => {
      if (regionFilter) {
        const current = String(regionFilter.value || "");
        const options = regionItems
          .map((item) => `<option value="${escapeHtml(item.id)}">${safeText(item.name)}</option>`)
          .join("");
        regionFilter.innerHTML = `<option value="">全部辖区</option>${options}`;
        regionFilter.value = current;
        bindSelectVisibleLimit(regionFilter, 5);
      }
      if (policeFilter) {
        const current = String(policeFilter.value || "");
        const options = policeItems
          .map((item) => `<option value="${escapeHtml(item.id)}">${safeText(item.name)}</option>`)
          .join("");
        policeFilter.innerHTML = `<option value="">全部警种</option>${options}`;
        policeFilter.value = current;
        bindSelectVisibleLimit(policeFilter, 5);
      }
    };

    const buildDeviceMarker = (item) => {
      const lon = Number(item.longitude);
      const lat = Number(item.latitude);
      if (!Number.isFinite(lon) || !Number.isFinite(lat)) return null;
      const statusClass =
        item.status === "online" ? "online" : item.status === "fault" ? "warning" : "offline";
      const marker = new window.AMap.Marker({
        position: [lon, lat],
        title: item.name || item.device_id || "设备",
      });
      const labelContent = makeLabelContent(item, statusClass);
      marker.setLabel({
        direction: "top",
        offset: new window.AMap.Pixel(0, -10),
        content: labelContent,
      });
      marker.setExtData({
        status: item.status,
        regionId: item.region_id,
        policeId: item.police_type_id,
        deviceId: item.device_id,
        streamUrl: item.stream_url,
        labelContent,
      });
      marker.on("click", () => {
        infoWindow.setContent(buildInfoContent(item));
        infoWindow.open(map, marker.getPosition());
      });
      const markerDeviceId = String(item.device_id || "").trim().toUpperCase();
      if (markerDeviceId) {
        markerByDeviceId.set(markerDeviceId, marker);
      }
      return marker;
    };

    const rebuildDeviceMarkers = async (deviceItems) => {
      markers.forEach((marker) => marker.setMap(null));
      markers.length = 0;
      markerByDeviceId.clear();
      const source = Array.isArray(deviceItems) ? deviceItems : [];
      const validItems = source.filter(
        (item) => Number.isFinite(Number(item.longitude)) && Number.isFinite(Number(item.latitude))
      );
      const chunkSize = 120;
      for (let index = 0; index < validItems.length; index += chunkSize) {
        const chunk = validItems.slice(index, index + chunkSize);
        const chunkMarkers = [];
        chunk.forEach((item) => {
          const marker = buildDeviceMarker(item);
          if (marker) {
            chunkMarkers.push(marker);
          }
        });
        if (chunkMarkers.length) {
          map.add(chunkMarkers);
          markers.push(...chunkMarkers);
        }
        if (index + chunkSize < validItems.length) {
          await new Promise((resolve) => window.requestAnimationFrame(resolve));
        }
      }
    };

    let devicesLoading = false;
    const loadDevicesAndRender = async () => {
      if (devicesLoading) return;
      devicesLoading = true;
      try {
        const devicesPayload = await apiFetch("/api/devices/");
        items = Array.isArray(devicesPayload.items) ? devicesPayload.items : [];
        deviceById = new Map(items.map((item) => [item.device_id, item]));
        regionItems = getDeviceTaxonomyOptions(items, "region_id", "region__name");
        policeItems = getDeviceTaxonomyOptions(items, "police_type_id", "police_type__name");
        syncDeviceFilterOptions();

        const first = items.find(
          (item) => Number.isFinite(Number(item.longitude)) && Number.isFinite(Number(item.latitude))
        );
        if (first) {
          const targetCenter = [Number(first.longitude), Number(first.latitude)];
          const currentCenter =
            map && typeof map.getCenter === "function" ? map.getCenter() : { lng: DEFAULT_CENTER[0], lat: DEFAULT_CENTER[1] };
          const currentLng = Number(
            currentCenter && typeof currentCenter.getLng === "function"
              ? currentCenter.getLng()
              : currentCenter && currentCenter.lng
          );
          const currentLat = Number(
            currentCenter && typeof currentCenter.getLat === "function"
              ? currentCenter.getLat()
              : currentCenter && currentCenter.lat
          );
          const nearDefault =
            Number.isFinite(currentLng) &&
            Number.isFinite(currentLat) &&
            Math.abs(currentLng - DEFAULT_CENTER[0]) < 0.0001 &&
            Math.abs(currentLat - DEFAULT_CENTER[1]) < 0.0001;
          if (nearDefault && typeof map.setCenter === "function") {
            map.setCenter(targetCenter);
          }
        }

        await rebuildDeviceMarkers(items);
        applyLabelToggle();
        applyFilters({ force: true, skipAlertRefresh: true });
      } catch (err) {
        console.warn("加载 GIS 设备失败", err);
      } finally {
        devicesLoading = false;
      }
    };

    const clearAlertOverlays = () => {
      alertOverlayByKey.forEach((item) => {
        if (item && item.circle && typeof item.circle.setMap === "function") {
          item.circle.setMap(null);
        }
        if (item && item.text && typeof item.text.setMap === "function") {
          item.text.setMap(null);
        }
      });
      alertOverlayByKey.clear();
      alertCircles.length = 0;
      alertTexts.length = 0;
    };

    const renderAlertSummary = (payload) => {
      if (!alertSummary) return;
      const data = payload || {};
      const list = data.items || [];
      const windowKey = data.window || (windowFilter ? windowFilter.value : "24h");
      const windowText = windowLabelMap[windowKey] || "最近 24 小时";
      let normal = 0;
      let major = 0;
      let urgent = 0;
      list.forEach((row) => {
        normal += Number(row.normal_count || 0);
        major += Number(row.important_count || 0);
        urgent += Number(row.urgent_count || 0);
      });
      const total = Number(data.total_events || 0);
      alertSummary.textContent = `告警热区：${windowText} ${total} 条（紧急 ${urgent} / 重要 ${major} / 一般 ${normal}）`;
    };

    const buildAlertOverlayKey = (row, lon, lat) => {
      const deviceId = String((row && row.device_id) || "").trim();
      if (deviceId) return `device:${deviceId}`;
      return `coord:${Number(lon).toFixed(6)},${Number(lat).toFixed(6)}`;
    };

    const renderAlertOverlayPopup = (row, pos) => {
      const topType = typeLabels[row.top_event_type] || row.top_event_type || "--";
      const latest = formatTime(row.latest_event_at);
      const device = deviceById.get(row.device_id) || {};
      const deviceName = row.device_name || device.name || row.device_id || "设备";
      const urgent = Number(row.urgent_count || 0);
      const major = Number(row.important_count || 0);
      const normal = Number(row.normal_count || 0);
      const total = Number(row.event_count || 0);
      infoWindow.setContent(`
        <div class="gis-info">
          <div class="gis-info-title">${safeText(deviceName, "设备")}</div>
          <div class="gis-info-line"><strong>编号：</strong>${safeText(row.device_id || "--")}</div>
          <div class="gis-info-line"><strong>告警总数：</strong>${total}</div>
          <div class="gis-info-line"><strong>紧急 / 重要 / 一般：</strong>${urgent} / ${major} / ${normal}</div>
          <div class="gis-info-line"><strong>高频类型：</strong>${safeText(topType)}</div>
          <div class="gis-info-line"><strong>最新时间：</strong>${safeText(latest)}</div>
        </div>
      `);
      infoWindow.open(map, pos);
    };

    const renderAlertOverlays = (payload) => {
      const shouldShow = !toggleAlerts || toggleAlerts.checked;
      const list = Array.isArray(payload && payload.items) ? payload.items : [];
      const activeKeys = new Set();

      list.forEach((row) => {
        const lon = Number(row.longitude);
        const lat = Number(row.latitude);
        if (!Number.isFinite(lon) || !Number.isFinite(lat)) return;
        const pos = [lon, lat];
        const urgent = Number(row.urgent_count || 0);
        const major = Number(row.important_count || 0);
        const total = Number(row.event_count || 0);
        const color = urgent > 0 ? "#ef4444" : major > 0 ? "#f97316" : "#0ea5e9";
        const radius = Math.min(1400, 120 + total * 45);
        const key = buildAlertOverlayKey(row, lon, lat);
        activeKeys.add(key);

        let overlay = alertOverlayByKey.get(key);
        if (!overlay) {
          const circle = new window.AMap.Circle({
            center: pos,
            radius,
            strokeColor: color,
            strokeWeight: 2,
            fillColor: color,
            fillOpacity: 0.2,
            zIndex: 20,
          });
          circle.on("click", () => {
            const data = circle.getExtData() || {};
            const currentRow = data.row || row;
            const currentPos = data.pos || pos;
            renderAlertOverlayPopup(currentRow, currentPos);
          });
          const countText = new window.AMap.Text({
            text: String(total),
            position: pos,
            offset: new window.AMap.Pixel(0, 0),
            style: {
              background: "rgba(15, 27, 36, 0.8)",
              border: "1px solid rgba(255,255,255,0.22)",
              borderRadius: "999px",
              color: "#f8fafc",
              padding: "2px 7px",
              fontSize: "12px",
              fontWeight: "700",
            },
            zIndex: 21,
          });
          overlay = { circle, text: countText };
          alertOverlayByKey.set(key, overlay);
        }

        if (overlay.circle && typeof overlay.circle.setExtData === "function") {
          overlay.circle.setExtData({ row, pos });
        }
        if (overlay.circle && typeof overlay.circle.setOptions === "function") {
          overlay.circle.setOptions({
            center: pos,
            radius,
            strokeColor: color,
            fillColor: color,
            fillOpacity: 0.2,
          });
        }
        if (overlay.text) {
          if (typeof overlay.text.setPosition === "function") {
            overlay.text.setPosition(pos);
          }
          if (typeof overlay.text.setText === "function") {
            overlay.text.setText(String(total));
          }
        }
        if (overlay.circle && typeof overlay.circle.setMap === "function") {
          overlay.circle.setMap(shouldShow ? map : null);
        }
        if (overlay.text && typeof overlay.text.setMap === "function") {
          overlay.text.setMap(shouldShow ? map : null);
        }
      });

      Array.from(alertOverlayByKey.entries()).forEach(([key, overlay]) => {
        if (activeKeys.has(key)) return;
        if (overlay && overlay.circle && typeof overlay.circle.setMap === "function") {
          overlay.circle.setMap(null);
        }
        if (overlay && overlay.text && typeof overlay.text.setMap === "function") {
          overlay.text.setMap(null);
        }
        alertOverlayByKey.delete(key);
      });

      alertCircles.length = 0;
      alertTexts.length = 0;
      alertOverlayByKey.forEach((overlay) => {
        if (overlay && overlay.circle) {
          alertCircles.push(overlay.circle);
        }
        if (overlay && overlay.text) {
          alertTexts.push(overlay.text);
        }
      });
    };

    const buildAlertDistributionRequest = () => {
      const params = new URLSearchParams();
      if (scopeFilter && scopeFilter.value) params.set("scope", scopeFilter.value);
      if (levelFilter && levelFilter.value) params.set("level", levelFilter.value);
      if (windowFilter && windowFilter.value) params.set("window", windowFilter.value);
      if (statusFilter && statusFilter.value) params.set("status", statusFilter.value);
      if (regionFilter && regionFilter.value) params.set("region_id", regionFilter.value);
      if (policeFilter && policeFilter.value) params.set("police_type_id", policeFilter.value);
      const query = params.toString();
      const url = query
        ? `/api/gis/event-distribution/?${query}`
        : "/api/gis/event-distribution/";
      return { query, url };
    };

    const loadAlertDistribution = async (options = {}) => {
      const force = Boolean(options.force);
      const request = buildAlertDistributionRequest();
      const queryKey = request.query || "__default__";
      const cached = alertPayloadCache.get(queryKey);
      if (
        !force &&
        cached &&
        cached.payload &&
        Number.isFinite(Number(cached.updatedAt)) &&
        Date.now() - Number(cached.updatedAt) < ALERT_PAYLOAD_TTL_MS
      ) {
        latestAlertData = cached.payload;
        renderAlertSummary(latestAlertData);
        renderAlertOverlays(latestAlertData);
        return;
      }
      if (alertFetchAbortController) {
        try {
          alertFetchAbortController.abort();
        } catch (error) {
          // ignore abort failure
        }
      }
      alertFetchAbortController = typeof AbortController !== "undefined" ? new AbortController() : null;
      const fetchSeq = ++alertFetchSeq;
      try {
        const response = await fetch(request.url, {
          headers: {
            Accept: "application/json",
            "X-Requested-With": "XMLHttpRequest",
          },
          credentials: "same-origin",
          cache: "no-store",
          signal: alertFetchAbortController ? alertFetchAbortController.signal : undefined,
        });
        const raw = await response.text();
        let payload = {};
        if (raw) {
          try {
            payload = JSON.parse(raw);
          } catch (error) {
            payload = {};
          }
        }
        if (!response.ok) {
          const message = String(payload && payload.error ? payload.error : `请求失败: ${response.status}`);
          throw new Error(message);
        }
        if (fetchSeq < alertAppliedSeq) return;
        alertAppliedSeq = fetchSeq;
        latestAlertData = payload || {};
        alertPayloadCache.set(queryKey, {
          payload: latestAlertData,
          updatedAt: Date.now(),
        });
        if (alertPayloadCache.size > 12) {
          const oldestKey = alertPayloadCache.keys().next();
          if (oldestKey && oldestKey.value) {
            alertPayloadCache.delete(oldestKey.value);
          }
        }
        renderAlertSummary(latestAlertData);
        renderAlertOverlays(latestAlertData);
      } catch (err) {
        const aborted =
          !!err && (String(err.name || "").toLowerCase() === "aborterror" || /aborted/i.test(String(err.message || "")));
        if (aborted) return;
        console.warn("获取告警分布失败", err);
      } finally {
        if (fetchSeq === alertFetchSeq) {
          alertFetchAbortController = null;
        }
      }
    };

    const scheduleAlertDistribution = (options = {}) => {
      const immediate = Boolean(options.immediate);
      const force = Boolean(options.force);
      if (alertLoadDebounceTimer) {
        window.clearTimeout(alertLoadDebounceTimer);
        alertLoadDebounceTimer = null;
      }
      if (immediate) {
        void loadAlertDistribution({ force });
        return;
      }
      alertLoadDebounceTimer = window.setTimeout(() => {
        alertLoadDebounceTimer = null;
        void loadAlertDistribution({ force });
      }, ALERT_DEBOUNCE_MS);
    };

    const setVectorFeatures = (showLabels) => {
      if (typeof map.setFeatures === "function") {
        map.setFeatures(showLabels ? ["bg", "road", "building", "point"] : ["bg", "building"]);
      }
    };

    let boundaryLayer = null;
    const boundaryTexts = [];
    const applyBoundary = () => {
      if (!toggleBoundary) return;
      const shouldShow = toggleBoundary.checked;
      if (boundaryLayer) {
        if (shouldShow) {
          map.addLayer(boundaryLayer);
        } else {
          map.removeLayer(boundaryLayer);
        }
      }
      boundaryTexts.forEach((text) => {
        text.setMap(shouldShow ? map : null);
      });
    };

    const applyLayers = () => {
      const layers = [];
      const showSatellite = toggleSatellite && toggleSatellite.checked;
      const showPlace = togglePlace ? togglePlace.checked : true;
      const showTraffic = toggleTraffic && toggleTraffic.checked;

      if (showSatellite) {
        layers.push(satelliteLayer);
        if (showPlace) {
          layers.push(roadNetLayer);
        }
      } else {
        layers.push(baseLayer);
        setVectorFeatures(showPlace);
      }
      if (showTraffic) {
        layers.push(trafficLayer);
      }
      map.setLayers(layers);
      applyBoundary();
    };

    const applyLabelToggle = () => {
      if (!toggleLabels) return;
      markers.forEach((marker) => {
        const data = marker.getExtData() || {};
        if (toggleLabels.checked) {
          marker.setLabel({
            direction: "top",
            offset: new window.AMap.Pixel(0, -10),
            content: data.labelContent || "",
          });
        } else {
          marker.setLabel(null);
        }
      });
    };

    let lastMarkerFilterToken = "";
    const applyFilters = (options = {}) => {
      const force = Boolean(options.force);
      const skipAlertRefresh = Boolean(options.skipAlertRefresh);
      const filterValue = statusFilter ? statusFilter.value : "";
      const regionValue = regionFilter ? regionFilter.value : "";
      const policeValue = policeFilter ? policeFilter.value : "";
      const filterToken = [filterValue, regionValue, policeValue].join("|");
      if (!force && filterToken === lastMarkerFilterToken) {
        if (!skipAlertRefresh) {
          scheduleAlertDistribution();
        }
        return;
      }
      lastMarkerFilterToken = filterToken;
      markers.forEach((marker) => {
        const data = marker.getExtData() || {};
        const matchStatus = !filterValue || data.status === filterValue;
        const matchRegion = !regionValue || String(data.regionId || "") === String(regionValue);
        const matchPolice = !policeValue || String(data.policeId || "") === String(policeValue);
        const shouldShow = matchStatus && matchRegion && matchPolice;
        const currentlyVisible = !!marker.getMap();
        if (shouldShow && !currentlyVisible) {
          marker.setMap(map);
        } else if (!shouldShow && currentlyVisible) {
          marker.setMap(null);
        }
      });
      if (!skipAlertRefresh) {
        scheduleAlertDistribution();
      }
    };

    if (toggleTraffic) {
      toggleTraffic.addEventListener("change", applyLayers);
    }
    if (toggleSatellite) {
      toggleSatellite.addEventListener("change", applyLayers);
    }
    if (togglePlace) {
      togglePlace.addEventListener("change", applyLayers);
    }
    if (toggleBoundary) {
      toggleBoundary.addEventListener("change", applyBoundary);
    }
    if (toggleLabels) {
      toggleLabels.addEventListener("change", applyLabelToggle);
    }
    if (toggleAlerts) {
      toggleAlerts.addEventListener("change", () => {
        if (latestAlertData) {
          renderAlertOverlays(latestAlertData);
        } else {
          scheduleAlertDistribution({ immediate: true });
        }
      });
    }
    if (statusFilter) {
      statusFilter.addEventListener("change", applyFilters);
    }
    if (regionFilter) {
      regionFilter.addEventListener("change", applyFilters);
    }
    if (policeFilter) {
      policeFilter.addEventListener("change", applyFilters);
    }
    if (scopeFilter) {
      scopeFilter.addEventListener("change", () => scheduleAlertDistribution());
    }
    if (levelFilter) {
      levelFilter.addEventListener("change", () => scheduleAlertDistribution());
    }
    if (windowFilter) {
      windowFilter.addEventListener("change", () => scheduleAlertDistribution());
    }
    if (refreshAlertsBtn) {
      refreshAlertsBtn.addEventListener("click", () => scheduleAlertDistribution({ immediate: true, force: true }));
    }
    if (fitBtn) {
      fitBtn.addEventListener("click", () => {
        const visibleMarkers = markers.filter((marker) => !!marker.getMap());
        if (visibleMarkers.length) {
          map.setFitView(visibleMarkers);
        } else if (markers.length) {
          map.setFitView(markers);
        }
      });
    }

    applyLayers();

    if (window.AMap.DistrictLayer && window.AMap.DistrictLayer.Province) {
      boundaryLayer = new window.AMap.DistrictLayer.Province({
        zIndex: 8,
        depth: 1,
        styles: {
          "province-stroke": "rgba(255, 255, 255, 0.35)",
          "city-stroke": "rgba(255, 255, 255, 0.2)",
          "county-stroke": "rgba(255, 255, 255, 0.12)",
          fill: "rgba(32, 58, 78, 0.05)",
        },
      });
      map.addLayer(boundaryLayer);
    } else {
      console.warn("当前高德 API 未提供 DistrictLayer，无法展示行政区划边界");
    }

    const parseCenter = (raw) => {
      if (!raw) return null;
      if (Array.isArray(raw)) return raw;
      if (typeof raw === "string") {
        const parts = raw.split(",").map((value) => parseFloat(value));
        return parts.length === 2 ? parts : null;
      }
      return null;
    };

    if (window.AMap.plugin) {
      window.setTimeout(() => {
        if (toggleBoundary && !toggleBoundary.checked) return;
        window.AMap.plugin("AMap.DistrictSearch", () => {
          const districtSearch = new window.AMap.DistrictSearch({
            level: "country",
            subdistrict: 1,
            extensions: "base",
          });
          districtSearch.search("中国", (status, result) => {
            if (status !== "complete" || !result.districtList || !result.districtList.length) {
              return;
            }
            const provinces = result.districtList[0].districtList || [];
            provinces.forEach((province) => {
              const centerPos = parseCenter(province.center);
              if (!centerPos) return;
              const label = new window.AMap.Text({
                text: province.name,
                position: centerPos,
                offset: new window.AMap.Pixel(0, 0),
                style: {
                  background: "rgba(15, 27, 36, 0.65)",
                  color: "#f1f5f9",
                  padding: "2px 6px",
                  borderRadius: "8px",
                  border: "1px solid rgba(255,255,255,0.15)",
                  fontSize: "12px",
                },
              });
              boundaryTexts.push(label);
            });
            applyBoundary();
          });
        });
      }, 320);
    }

    applyFilters({ force: true, skipAlertRefresh: true });
    scheduleAlertDistribution({ immediate: true, force: true });
    void loadDevicesAndRender();
    window.setTimeout(() => {
      runSearchDiagnostics({ silent: true }).catch(() => {});
    }, 0);
  };

  const initPasswordToggles = () => {
    const buttons = document.querySelectorAll(".input-action[data-toggle-target]");
    if (!buttons.length) return;
    buttons.forEach((btn) => {
      if (btn.dataset.bound) return;
      btn.dataset.bound = "1";
      btn.addEventListener("click", () => {
        const targetId = btn.dataset.toggleTarget;
        const input = document.getElementById(targetId);
        if (!input) return;
        const isPassword = input.getAttribute("type") === "password";
        input.setAttribute("type", isPassword ? "text" : "password");
        btn.classList.toggle("is-on", isPassword);
        btn.setAttribute("aria-label", isPassword ? "隐藏密码" : "显示密码");
      });
    });
  };

  const closeOtherNavGroups = (current) => {
    document.querySelectorAll(".nav-group").forEach((group) => {
      if (group !== current) {
        group.classList.remove("open");
      }
    });
  };

  const openOnlyNavGroup = (group) => {
    if (!group) return;
    closeOtherNavGroups(group);
    group.classList.add("open");
  };

  const initNavGroups = () => {
    document.querySelectorAll(".nav-group-toggle").forEach((toggle) => {
      if (toggle.dataset.bound) return;
      toggle.dataset.bound = "1";
      toggle.addEventListener("click", () => {
        const group = toggle.closest(".nav-group");
        if (!group) return;
        const shouldOpen = !group.classList.contains("open");
        if (shouldOpen) {
          openOnlyNavGroup(group);
        } else {
          group.classList.remove("open");
        }
      });
    });
    document.querySelectorAll(".nav-subgroup-toggle").forEach((toggle) => {
      if (toggle.dataset.bound) return;
      toggle.dataset.bound = "1";
      toggle.addEventListener("click", () => {
        const group = toggle.closest(".nav-subgroup");
        if (!group) return;
        group.classList.toggle("open");
      });
    });
  };

  const cleanupStreams = () => {
    if (trafficLiveTimer) {
      clearInterval(trafficLiveTimer);
      trafficLiveTimer = null;
    }
    if (personnelLiveTimer) {
      clearInterval(personnelLiveTimer);
      personnelLiveTimer = null;
    }
    document.querySelectorAll(".video-player").forEach((video) => {
      video.pause();
      video.removeAttribute("src");
      video.load();
    });
    localStorage.setItem("streamCooldownUntil", String(Date.now() + 2500));
    document.querySelectorAll(".video-mjpeg").forEach((image) => {
      if (image._retryTimer) {
        clearTimeout(image._retryTimer);
        image._retryTimer = null;
      }
      if (image._watchdog) {
        clearTimeout(image._watchdog);
        image._watchdog = null;
      }
      image.onload = null;
      image.onerror = null;
      image.removeAttribute("src");
      const clone = image.cloneNode(false);
      clone.className = image.className;
      clone.id = image.id;
      image.replaceWith(clone);
    });
  };

  const bindNavCleanup = () => {
    document.querySelectorAll(".nav-item").forEach((item) => {
      if (item.dataset.bound) return;
      item.dataset.bound = "1";
      item.addEventListener("click", () => {
        cleanupStreams();
        const group = item.closest(".nav-group");
        if (group) {
          openOnlyNavGroup(group);
        }
      });
    });
  };

  const refreshStreams = async () => {
    try {
      if (page === "dashboard") await renderDashboard();
      if (page === "devices") await renderDashboard();
      if (page === "devices") await renderDevices();
      if (page === "traffic") initTrafficStream();
      if (page === "personnel") initPersonnelStream();
      if (page === "drone") await renderDrone();
    } catch (error) {
      console.error(error);
    }
  };

  const stopDevicesAutoRefresh = () => {
    if (devicesAutoRefreshTimer) {
      clearInterval(devicesAutoRefreshTimer);
      devicesAutoRefreshTimer = null;
    }
  };

  const stopDroneTelemetryPolling = () => {
    if (droneTelemetryTimer) {
      clearInterval(droneTelemetryTimer);
      droneTelemetryTimer = null;
    }
    if (droneAlertsTimer) {
      clearInterval(droneAlertsTimer);
      droneAlertsTimer = null;
    }
    if (dronePlaybackTimer) {
      clearInterval(dronePlaybackTimer);
      dronePlaybackTimer = null;
    }
    if (droneStreamStatsTimer) {
      clearInterval(droneStreamStatsTimer);
      droneStreamStatsTimer = null;
    }
    if (droneVideoAiTimer) {
      clearInterval(droneVideoAiTimer);
      droneVideoAiTimer = null;
    }
    if (droneVideoAiRefreshTimer) {
      clearTimeout(droneVideoAiRefreshTimer);
      droneVideoAiRefreshTimer = null;
    }
    if (droneLiveEventSource) {
      try {
        droneLiveEventSource.close();
      } catch (error) {
        console.warn("close drone live event source failed", error);
      }
      droneLiveEventSource = null;
    }
    if (droneLiveSocket) {
      try {
        droneLiveSocket._manualClose = true;
        droneLiveSocket.close();
      } catch (error) {
        console.warn("close drone live socket failed", error);
      }
      droneLiveSocket = null;
    }
  };

  const initDevicesAutoRefresh = () => {
    if (page !== "devices" || devicesAutoRefreshTimer) return;
    devicesAutoRefreshTimer = setInterval(() => {
      if (document.hidden) return;
      Promise.all([renderDashboard(), renderDevices()]).catch((error) => {
        console.error(error);
      });
    }, 15000);
  };

  const renderUsers = async () => {
    const tbody = document.getElementById("users-table-body");
    if (!tbody) return;

    const currentUserId = document.body.dataset.userId || "";

    try {
      const res = await apiFetch("/api/users/");
      const items = res.items || [];
      tbody.innerHTML = "";
      if (!items.length) {
        tbody.innerHTML = '<tr><td colspan="4">暂无数据</td></tr>';
        return;
      }

      items.forEach((item) => {
        const role = item.is_superuser || item.is_staff ? "管理员" : "普通用户";
        const status = item.is_active ? "启用" : "已禁用";
        let action = "--";
        if (String(item.id) === String(currentUserId)) {
          action = '<span class="link-muted">当前账号</span>';
        } else if (item.is_superuser) {
          action = '<span class="link-muted">不可操作</span>';
        } else {
          action = item.is_active
            ? `<a href="#" class="link danger user-disable" data-id="${item.id}">禁用</a>`
            : `<a href="#" class="link user-enable" data-id="${item.id}">启用</a>`;
        }

        const row = document.createElement("tr");
        row.innerHTML = `
          <td>${item.username}</td>
          <td>${role}</td>
          <td>${status}</td>
          <td>${action}</td>
        `;
        tbody.appendChild(row);
      });
    } catch (err) {
      console.error(err);
      tbody.innerHTML = '<tr><td colspan="4">加载失败，请稍后重试</td></tr>';
    }

    if (!tbody.dataset.bound) {
      tbody.dataset.bound = "1";
      tbody.addEventListener("click", (event) => {
        const disableBtn = event.target.closest(".user-disable");
        const enableBtn = event.target.closest(".user-enable");
        const target = disableBtn || enableBtn;
        if (!target) return;
        event.preventDefault();
        const userId = target.dataset.id;
        const action = disableBtn ? "disable" : "enable";
        const message = disableBtn ? "确认禁用该账号？" : "确认启用该账号？";
        if (!window.confirm(message)) return;
        postJson(`/api/users/${userId}/status/`, { action })
          .then(() => renderUsers())
          .catch((error) => {
            console.error(error);
            alert("操作失败，请检查权限或稍后再试");
          });
      });
    }
  };

  const initSystemConfig = () => {
    if (page !== "system-config") return;

    const enabledEl = document.getElementById("platform-runtime-alert-enabled");
    const cooldownEl = document.getElementById("platform-runtime-alert-cooldown");
    const recoveryEl = document.getElementById("platform-runtime-emit-recovery");
    const qualityEnabledEl = document.getElementById("platform-quality-alert-enabled");
    const qualityMinIssuesEl = document.getElementById("platform-quality-alert-min-issues");
    const qualityCooldownEl = document.getElementById("platform-quality-alert-cooldown");
    const eventRuleEnabledEl = document.getElementById("platform-event-rule-enabled");
    const eventRuleSuppressEnabledEl = document.getElementById("platform-event-rule-suppress-enabled");
    const eventRuleWindowEl = document.getElementById("platform-event-rule-window-seconds");
    const eventRuleEscalateEnabledEl = document.getElementById("platform-event-rule-escalate-enabled");
    const eventRuleEscalateThresholdEl = document.getElementById("platform-event-rule-escalate-threshold");
    const eventRuleMaxLevelEl = document.getElementById("platform-event-rule-max-level");
    const eventRuleUseIdentityEl = document.getElementById("platform-event-rule-use-identity");
    const eventRuleEventTypesEl = document.getElementById("platform-event-rule-event-types");
    const platformSaveBtn = document.getElementById("platform-runtime-save");
    const platformReloadBtn = document.getElementById("platform-runtime-reload");
    const platformTipEl = document.getElementById("platform-runtime-tip");
    const trafficTrackerBackendEl = document.getElementById("traffic-worker-tracker-backend");
    const trafficTrackPersistEl = document.getElementById("traffic-worker-track-persist");
    const trafficSahiEnabledEl = document.getElementById("traffic-worker-sahi-enabled");
    const trafficSahiSliceHeightEl = document.getElementById("traffic-worker-sahi-slice-height");
    const trafficSahiSliceWidthEl = document.getElementById("traffic-worker-sahi-slice-width");
    const trafficSahiOverlapHeightEl = document.getElementById("traffic-worker-sahi-overlap-height");
    const trafficSahiOverlapWidthEl = document.getElementById("traffic-worker-sahi-overlap-width");
    const trafficOcrConfGateEl = document.getElementById("traffic-worker-ocr-conf-gate");
    const trafficOcrRecalEnabledEl = document.getElementById("traffic-worker-ocr-recal-enabled");
    const trafficOcrRecalWOcrEl = document.getElementById("traffic-worker-ocr-recal-w-ocr");
    const trafficOcrRecalWDetEl = document.getElementById("traffic-worker-ocr-recal-w-det");
    const trafficOcrRecalWAssocEl = document.getElementById("traffic-worker-ocr-recal-w-assoc");
    const trafficOcrRecalWQualityEl = document.getElementById("traffic-worker-ocr-recal-w-quality");
    const trafficOcrRecalMinQualityEl = document.getElementById("traffic-worker-ocr-recal-min-quality");
    const trafficSaveBtn = document.getElementById("traffic-worker-save");
    const trafficReloadBtn = document.getElementById("traffic-worker-reload");
    const trafficTipEl = document.getElementById("traffic-worker-tip");
    const envSahiEnabledEl = document.getElementById("environment-worker-sahi-enabled");
    const envSahiSliceHeightEl = document.getElementById("environment-worker-sahi-slice-height");
    const envSahiSliceWidthEl = document.getElementById("environment-worker-sahi-slice-width");
    const envSahiOverlapHeightEl = document.getElementById("environment-worker-sahi-overlap-height");
    const envSahiOverlapWidthEl = document.getElementById("environment-worker-sahi-overlap-width");
    const envSaveBtn = document.getElementById("environment-worker-save");
    const envReloadBtn = document.getElementById("environment-worker-reload");
    const envTipEl = document.getElementById("environment-worker-tip");
    const qualityRefreshBtn = document.getElementById("quality-runtime-refresh");
    const qualityExportBtn = document.getElementById("quality-runtime-export");
    const qualityWindowEl = document.getElementById("quality-runtime-window");
    const qualityDeviceEl = document.getElementById("quality-runtime-device");
    const qualityIssueOnlyEl = document.getElementById("quality-runtime-issue-only");
    const qualityAlertOnlyEl = document.getElementById("quality-runtime-alert-only");
    const qualityBadgeEl = document.getElementById("quality-runtime-badge");
    const qualityTotalEl = document.getElementById("quality-runtime-total");
    const qualityAlertTotalEl = document.getElementById("quality-runtime-alert-total");
    const qualityTopIssueEl = document.getElementById("quality-runtime-top-issue");
    const qualityIssuesEl = document.getElementById("quality-runtime-issues");
    const qualityTableBodyEl = document.getElementById("quality-runtime-table-body");
    const qualityTipEl = document.getElementById("quality-runtime-tip");
    const ingestCheckBtn = document.getElementById("ingest-security-check");
    const ingestTipEl = document.getElementById("ingest-security-tip");
    const ingestBadgeEl = document.getElementById("ingest-security-overall-badge");
    const ingestReadonlyEl = document.getElementById("ingest-security-readonly");
    const ingestChecksEl = document.getElementById("ingest-security-checks");
    const ingestHistoryEl = document.getElementById("ingest-security-history");
    const ingestHistoryFilterEl = document.getElementById("ingest-security-history-filter");
    const ingestHistoryIssuesOnlyEl = document.getElementById("ingest-security-history-issues-only");
    const ingestHistoryRefreshBtn = document.getElementById("ingest-security-history-refresh");
    const ingestHistoryMoreBtn = document.getElementById("ingest-security-history-more");
    const ingestAdviceMap = new Map();
    const ingestHistoryState = {
      items: [],
      offset: 0,
      limit: 8,
      hasMore: false,
    };
    if (!enabledEl || !cooldownEl || !recoveryEl || !platformSaveBtn || !platformReloadBtn) return;

    const isStaff = String(document.body.dataset.userStaff || "") === "1";
    const toBool = (value, fallback = false) => {
      if (typeof value === "boolean") return value;
      const text = String(value ?? "").trim().toLowerCase();
      if (!text) return fallback;
      return ["1", "true", "yes", "on"].includes(text);
    };
    const clampNumber = (value, min, max, fallback) => {
      const num = Number(value);
      if (!Number.isFinite(num)) return fallback;
      return Math.max(min, Math.min(max, num));
    };
    const normalizeEventRuleTypes = (value) => {
      const fallback = ["fire", "smoke", "intrusion", "fall", "crowd", "other"];
      const allowed = new Set(fallback);
      const input = Array.isArray(value)
        ? value
        : String(value ?? "")
            .split(/[,\s，;；]+/)
            .filter(Boolean);
      const picked = [];
      input.forEach((item) => {
        const token = String(item || "").trim().toLowerCase();
        if (!token || !allowed.has(token) || picked.includes(token)) return;
        picked.push(token);
      });
      return picked.length ? picked : fallback;
    };

    const setTip = (el, text, type = "") => {
      if (!el) return;
      el.textContent = text || "";
      el.classList.remove("success", "error");
      if (type === "success" || type === "error") {
        el.classList.add(type);
      }
    };
    const setPlatformTip = (text, type = "") => setTip(platformTipEl, text, type);
    const setTrafficTip = (text, type = "") => setTip(trafficTipEl, text, type);
    const setEnvTip = (text, type = "") => setTip(envTipEl, text, type);

    const setIngestTip = (text, type = "") => {
      setTip(ingestTipEl, text, type);
    };

    const setQualityTip = (text, type = "") => {
      setTip(qualityTipEl, text, type);
    };

    const updateIngestBadge = (overall = "") => {
      if (!ingestBadgeEl) return;
      const key = String(overall || "").trim().toLowerCase();
      ingestBadgeEl.classList.remove("neutral", "info", "warning", "danger");
      if (key === "pass") {
        ingestBadgeEl.textContent = "健康";
        ingestBadgeEl.classList.add("info");
      } else if (key === "warn") {
        ingestBadgeEl.textContent = "存在风险";
        ingestBadgeEl.classList.add("warning");
      } else if (key === "fail") {
        ingestBadgeEl.textContent = "不通过";
        ingestBadgeEl.classList.add("danger");
      } else {
        ingestBadgeEl.textContent = "待检测";
        ingestBadgeEl.classList.add("neutral");
      }
    };

    const updateQualityBadge = (summary) => {
      if (!qualityBadgeEl) return;
      const total = Number(summary?.total || 0);
      const alertTotal = Number(summary?.quality_alert_total || 0);
      qualityBadgeEl.classList.remove("neutral", "info", "warning", "danger");
      if (alertTotal > 0) {
        qualityBadgeEl.textContent = "存在质量告警";
        qualityBadgeEl.classList.add("danger");
      } else if (total > 0) {
        qualityBadgeEl.textContent = "已采集";
        qualityBadgeEl.classList.add("info");
      } else {
        qualityBadgeEl.textContent = "暂无数据";
        qualityBadgeEl.classList.add("neutral");
      }
    };

    const qualityIssueLabelMap = {
      brightness_low: "画面过暗",
      brightness_high: "画面过亮",
      contrast_low: "对比度过低",
      blur: "画面模糊",
      noise_high: "噪声过高",
      color_cast: "偏色异常",
      frame_freeze: "画面冻结",
    };

    const qualityIssueLabel = (key) => {
      const token = String(key || "").trim().toLowerCase();
      return qualityIssueLabelMap[token] || token || "--";
    };

    const renderQualityIssues = (issueMap) => {
      if (!qualityIssuesEl) return;
      const entries = Object.entries(issueMap || {})
        .map(([key, value]) => ({ key: String(key), count: Number(value || 0) }))
        .filter((row) => row.key && row.count > 0)
        .sort((a, b) => b.count - a.count);
      if (!entries.length) {
        qualityIssuesEl.innerHTML = '<li class="quality-runtime-empty">暂无问题数据</li>';
        if (qualityTopIssueEl) qualityTopIssueEl.textContent = "--";
        return;
      }
      if (qualityTopIssueEl) {
        const top = entries[0];
        qualityTopIssueEl.textContent = `${qualityIssueLabel(top.key)} (${top.count})`;
      }
      qualityIssuesEl.innerHTML = entries
        .slice(0, 8)
        .map(
          (row) => `
            <li>
              <span class="label">${escapeHtml(qualityIssueLabel(row.key))}</span>
              <span class="value">${row.count}</span>
            </li>
          `,
        )
        .join("");
    };

    const renderQualityTable = (items) => {
      if (!qualityTableBodyEl) return;
      const list = Array.isArray(items) ? items : [];
      if (!list.length) {
        qualityTableBodyEl.innerHTML = '<tr><td colspan="4">暂无数据</td></tr>';
        return;
      }
      qualityTableBodyEl.innerHTML = list
        .slice(0, 12)
        .map((item) => {
          const qualityRaw = Number(item?.quality);
          const qualityText = Number.isFinite(qualityRaw) ? qualityRaw.toFixed(1) : "--";
          const issues = Array.isArray(item?.issues)
            ? item.issues
                .map((token) => qualityIssueLabel(token))
                .filter(Boolean)
                .join("、")
            : "";
          const issueText = issues || qualityIssueLabel(item?.quality_issue) || "--";
          return `
            <tr>
              <td>${escapeHtml(formatTimeLocal(item?.occurred_at))}</td>
              <td>${escapeHtml(item?.device_id || "--")}</td>
              <td>${escapeHtml(qualityText)}</td>
              <td><span class="quality-runtime-issue-chip" title="${escapeHtml(issueText)}">${escapeHtml(issueText)}</span></td>
            </tr>
          `;
        })
        .join("");
    };

    const boolText = (value) => (value ? "开启" : "关闭");

    const renderIngestReadonly = (snapshot) => {
      if (!ingestReadonlyEl) return;
      const data = snapshot && typeof snapshot === "object" ? snapshot : {};
      const channels = data.token_channels || {};
      const channelText = Object.entries(channels)
        .map(([name, item]) => {
          const count = Number(item?.count || 0);
          const samples = Array.isArray(item?.samples) ? item.samples : [];
          const sampleText = samples.length ? samples.join(", ") : "--";
          return `${name}: ${count} (${sampleText})`;
        })
        .join(" | ");
      const rateChannels = data.rate_limit_channels || {};
      const rateText = Object.entries(rateChannels)
        .map(([name, sec]) => `${name}:${Number(sec || 0)}s`)
        .join(" | ");
      const rows = [
        ["鉴权强制", boolText(!!data.require_auth)],
        ["Session旁路", boolText(!!data.allow_session_auth)],
        ["签名校验", boolText(!!data.require_signature)],
        ["签名密钥", data.has_signing_secret ? String(data.signing_secret_masked || "--") : "未配置"],
        ["签名窗口", `${Number(data.signature_window_seconds || 0)}s`],
        ["Nonce TTL", `${Number(data.nonce_ttl_seconds || 0)}s`],
        ["全局限流", `${Number(data.rate_limit_seconds || 0)}s`],
        ["分通道限流", rateText || "--"],
        ["Token总数", String(Number(data.total_token_count || 0))],
        ["Token分布", channelText || "--"],
      ];
      ingestReadonlyEl.innerHTML = rows
        .map(
          ([label, value]) => `
            <div class="system-security-readonly-row">
              <span class="label">${escapeHtml(label)}</span>
              <span class="value">${escapeHtml(value)}</span>
            </div>
          `,
        )
        .join("");
    };

    const renderIngestChecks = (checks) => {
      if (!ingestChecksEl) return;
      const list = Array.isArray(checks) ? checks : [];
      if (!list.length) {
        ingestChecksEl.innerHTML = '<li class="system-security-check-item">暂无检查结果</li>';
        return;
      }
      ingestChecksEl.innerHTML = list
        .map((item) => {
          const status = String(item?.status || "").toLowerCase();
          const statusText = status === "pass" ? "通过" : status === "warn" ? "警告" : status === "fail" ? "失败" : "--";
          const message = String(item?.message || "--");
          const hint = String(item?.hint || "").trim();
          return `
            <li class="system-security-check-item ${escapeHtml(status)}">
              <span class="status">${escapeHtml(statusText)}</span>
              <span class="message">${escapeHtml(message)}</span>
              ${hint ? `<div class="hint">${escapeHtml(hint)}</div>` : ""}
            </li>
          `;
        })
        .join("");
    };

    const ingestOverallText = (overall) => {
      const key = String(overall || "").toLowerCase();
      if (key === "pass") return "健康";
      if (key === "warn") return "风险";
      if (key === "fail") return "失败";
      return "--";
    };

    const copyPlainText = async (text) => {
      const value = String(text || "").trim();
      if (!value) return false;
      if (navigator?.clipboard?.writeText) {
        await navigator.clipboard.writeText(value);
        return true;
      }
      const textarea = document.createElement("textarea");
      textarea.value = value;
      textarea.setAttribute("readonly", "readonly");
      textarea.style.position = "fixed";
      textarea.style.left = "-10000px";
      textarea.style.top = "-10000px";
      document.body.appendChild(textarea);
      textarea.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(textarea);
      return !!ok;
    };

    const updateIngestHistoryMore = () => {
      if (!ingestHistoryMoreBtn) return;
      const canMore = !!ingestHistoryState.hasMore;
      ingestHistoryMoreBtn.style.display = canMore ? "inline-flex" : "none";
      ingestHistoryMoreBtn.disabled = !canMore;
    };

    const renderIngestHistory = (items) => {
      if (!ingestHistoryEl) return;
      const list = Array.isArray(items) ? items : [];
      ingestAdviceMap.clear();
      if (!list.length) {
        ingestHistoryEl.innerHTML =
          '<li class="system-security-history-item empty">尚无检查记录</li>';
        updateIngestHistoryMore();
        return;
      }
      const issuesOnly = !!(ingestHistoryIssuesOnlyEl && ingestHistoryIssuesOnlyEl.checked);
      ingestHistoryEl.innerHTML = list
        .map((item) => {
          const overall = String(item?.overall || "").toLowerCase();
          const overallClass =
            overall === "pass" ? "info" : overall === "warn" ? "warning" : overall === "fail" ? "danger" : "neutral";
          const who = String(item?.triggered_by || "").trim() || "system";
          const source = String(item?.source || "").trim() || "--";
          const passCount = Number(item?.pass_count || 0);
          const warnCount = Number(item?.warn_count || 0);
          const failCount = Number(item?.fail_count || 0);
          const createdAt = item?.created_at ? formatTimeLocal(item.created_at) : "--";
          const checks = Array.isArray(item?.checks) ? item.checks : [];
          const actionable = checks.filter((check) => {
            if (!check || typeof check !== "object") return false;
            const status = String(check?.status || "").toLowerCase();
            return status === "warn" || status === "fail";
          });
          const adviceText = actionable
            .map((check) => {
              const status = String(check?.status || "").toLowerCase() === "fail" ? "失败" : "警告";
              const message = String(check?.message || "--").trim();
              const hint = String(check?.hint || "").trim();
              if (hint) {
                return `[${status}] ${message}；建议：${hint}`;
              }
              return `[${status}] ${message}`;
            })
            .join("\n");
          const logId = Number(item?.id || 0);
          if (logId > 0 && adviceText) {
            ingestAdviceMap.set(logId, adviceText);
          }
          const detailChecks = issuesOnly
            ? checks.filter((check) => {
                const status = String(check?.status || "").toLowerCase();
                return status === "warn" || status === "fail";
              })
            : checks;
          const checkRows = detailChecks
            .filter((check) => check && typeof check === "object")
            .map((check) => {
              const status = String(check?.status || "").toLowerCase();
              const statusText = status === "pass" ? "通过" : status === "warn" ? "警告" : status === "fail" ? "失败" : "--";
              const message = String(check?.message || "--");
              const hint = String(check?.hint || "").trim();
              const rowClass = status === "pass" ? "check-pass" : status === "warn" ? "check-warn" : status === "fail" ? "check-fail" : "";
              return `
                <li class="${rowClass}">
                  <span class="tag">[${escapeHtml(statusText)}]</span> ${escapeHtml(message)}
                  ${hint ? `<div class="hint">建议：${escapeHtml(hint)}</div>` : ""}
                </li>
              `;
            })
            .join("");
          const detailBlock = detailChecks.length
            ? `
                <details class="system-security-history-detail">
                  <summary>查看当次检查详情（${detailChecks.length}项）</summary>
                  <ul class="system-security-history-checks">
                    ${checkRows}
                  </ul>
                </details>
              `
            : (checks.length ? '<div class="system-security-history-detail-empty">当前筛选下无问题项</div>' : "");
          const copyAdviceBtn = logId > 0 && adviceText
            ? `<button type="button" class="btn btn-outline btn-sm ingest-copy-advice" data-log-id="${logId}">复制建议</button>`
            : "";
          return `
            <li class="system-security-history-item">
              <div class="meta">
                <span class="traffic-badge ${overallClass}">${escapeHtml(ingestOverallText(overall))}</span>
                <span class="who">${escapeHtml(createdAt)} · ${escapeHtml(who)} · ${escapeHtml(source)}</span>
              </div>
              <div class="summary">通过 ${passCount} / 警告 ${warnCount} / 失败 ${failCount}</div>
              ${copyAdviceBtn}
              ${detailBlock}
            </li>
          `;
        })
        .join("");
      updateIngestHistoryMore();
    };

    const loadIngestHistory = async ({ append = false } = {}) => {
      if (!ingestHistoryEl) return;
      try {
        if (ingestHistoryMoreBtn) ingestHistoryMoreBtn.disabled = true;
        const status = ingestHistoryFilterEl
          ? String(ingestHistoryFilterEl.value || "all").toLowerCase()
          : "all";
        const baseOffset = append ? Number(ingestHistoryState.offset || 0) : 0;
        const query = new URLSearchParams({
          limit: String(Number(ingestHistoryState.limit || 8)),
          offset: String(Math.max(0, baseOffset)),
          include_checks: "1",
          status: ["pass", "warn", "fail"].includes(status) ? status : "all",
        });
        const payload = await apiFetch(`/api/ingest/security-health/history/?${query.toString()}`);
        const incoming = Array.isArray(payload?.items) ? payload.items : [];
        ingestHistoryState.items = append ? [...ingestHistoryState.items, ...incoming] : incoming;
        ingestHistoryState.offset = Number(payload?.next_offset || ingestHistoryState.items.length || 0);
        ingestHistoryState.hasMore = !!payload?.has_more;
        renderIngestHistory(ingestHistoryState.items);
      } catch (error) {
        console.error(error);
        ingestHistoryEl.innerHTML =
          '<li class="system-security-history-item empty">加载历史失败</li>';
        ingestHistoryState.hasMore = false;
        updateIngestHistoryMore();
      } finally {
        if (ingestHistoryMoreBtn) {
          ingestHistoryMoreBtn.disabled = !ingestHistoryState.hasMore;
        }
      }
    };

    const applyResolved = (resolved) => {
      const data = resolved && typeof resolved === "object" ? resolved : {};
      enabledEl.checked = toBool(data.module_runtime_alert_enabled, true);
      recoveryEl.checked = toBool(data.module_runtime_emit_recovery, true);
      const cooldownRaw = Number(data.module_runtime_alert_cooldown_seconds);
      const cooldown = Number.isFinite(cooldownRaw) ? cooldownRaw : 300;
      cooldownEl.value = String(Math.max(0, Math.min(3600, Math.round(cooldown))));
      if (qualityEnabledEl) {
        qualityEnabledEl.checked = toBool(data.quality_alert_enabled, true);
      }
      if (qualityMinIssuesEl) {
        const minIssuesRaw = Number(data.quality_alert_min_issues);
        const minIssues = Number.isFinite(minIssuesRaw) ? minIssuesRaw : 1;
        qualityMinIssuesEl.value = String(Math.max(1, Math.min(10, Math.round(minIssues))));
      }
      if (qualityCooldownEl) {
        const qualityCooldownRaw = Number(data.quality_alert_cooldown_seconds);
        const qualityCooldown = Number.isFinite(qualityCooldownRaw) ? qualityCooldownRaw : 180;
        qualityCooldownEl.value = String(Math.max(10, Math.min(3600, Math.round(qualityCooldown))));
      }
      if (eventRuleEnabledEl) {
        eventRuleEnabledEl.checked = toBool(data.event_rule_enabled, true);
      }
      if (eventRuleSuppressEnabledEl) {
        eventRuleSuppressEnabledEl.checked = toBool(data.event_rule_suppress_enabled, true);
      }
      if (eventRuleWindowEl) {
        const windowRaw = Number(data.event_rule_window_seconds);
        const windowSec = Number.isFinite(windowRaw) ? windowRaw : 60;
        eventRuleWindowEl.value = String(Math.max(1, Math.min(3600, Math.round(windowSec))));
      }
      if (eventRuleEscalateEnabledEl) {
        eventRuleEscalateEnabledEl.checked = toBool(data.event_rule_escalate_enabled, true);
      }
      if (eventRuleEscalateThresholdEl) {
        const thresholdRaw = Number(data.event_rule_escalate_threshold);
        const threshold = Number.isFinite(thresholdRaw) ? thresholdRaw : 3;
        eventRuleEscalateThresholdEl.value = String(Math.max(1, Math.min(50, Math.round(threshold))));
      }
      if (eventRuleMaxLevelEl) {
        const maxLevelRaw = Number(data.event_rule_max_level);
        const maxLevel = Number.isFinite(maxLevelRaw) ? maxLevelRaw : 3;
        eventRuleMaxLevelEl.value = String(Math.max(1, Math.min(3, Math.round(maxLevel))));
      }
      if (eventRuleUseIdentityEl) {
        eventRuleUseIdentityEl.checked = toBool(data.event_rule_use_identity, true);
      }
      if (eventRuleEventTypesEl) {
        eventRuleEventTypesEl.value = normalizeEventRuleTypes(data.event_rule_event_types).join(",");
      }
    };

    const loadConfig = async () => {
      try {
        setPlatformTip("正在加载配置...");
        const res = await apiFetch("/api/worker-config/?scope=platform");
        applyResolved(res?.resolved || {});
        setPlatformTip("配置已加载");
      } catch (error) {
        console.error(error);
        setPlatformTip("加载失败，请稍后重试", "error");
      }
    };

    const applyTrafficResolved = (resolved) => {
      if (!trafficTrackerBackendEl) return;
      const data = resolved && typeof resolved === "object" ? resolved : {};
      const backend = String(data.tracker_backend || "botsort").trim().toLowerCase();
      const allowed = new Set(["simple_iou", "bytetrack", "botsort"]);
      trafficTrackerBackendEl.value = allowed.has(backend) ? backend : "botsort";
      if (trafficTrackPersistEl) {
        const persist = clampNumber(data.track_persist_seconds, 0.5, 30.0, 2.0);
        trafficTrackPersistEl.value = persist.toFixed(1);
      }
      if (trafficSahiEnabledEl) {
        trafficSahiEnabledEl.checked = toBool(data.sahi_enabled, true);
      }
      if (trafficSahiSliceHeightEl) {
        const h = Math.round(clampNumber(data.sahi_slice_height, 160, 1600, 640));
        trafficSahiSliceHeightEl.value = String(h);
      }
      if (trafficSahiSliceWidthEl) {
        const w = Math.round(clampNumber(data.sahi_slice_width, 160, 1600, 640));
        trafficSahiSliceWidthEl.value = String(w);
      }
      if (trafficSahiOverlapHeightEl) {
        const ovh = clampNumber(data.sahi_overlap_height_ratio, 0.05, 0.6, 0.25);
        trafficSahiOverlapHeightEl.value = ovh.toFixed(2);
      }
      if (trafficSahiOverlapWidthEl) {
        const ovw = clampNumber(data.sahi_overlap_width_ratio, 0.05, 0.6, 0.25);
        trafficSahiOverlapWidthEl.value = ovw.toFixed(2);
      }
      if (trafficOcrConfGateEl) {
        const gate = clampNumber(data.ocr_conf, 0.01, 1.0, 0.55);
        trafficOcrConfGateEl.value = gate.toFixed(2);
      }
      if (trafficOcrRecalEnabledEl) {
        trafficOcrRecalEnabledEl.checked = toBool(data.ocr_recalibrate_enabled, true);
      }
      if (trafficOcrRecalWOcrEl) {
        trafficOcrRecalWOcrEl.value = clampNumber(data.ocr_recal_w_ocr, 0.0, 1.0, 0.7).toFixed(2);
      }
      if (trafficOcrRecalWDetEl) {
        trafficOcrRecalWDetEl.value = clampNumber(data.ocr_recal_w_det, 0.0, 1.0, 0.2).toFixed(2);
      }
      if (trafficOcrRecalWAssocEl) {
        trafficOcrRecalWAssocEl.value = clampNumber(data.ocr_recal_w_assoc, 0.0, 1.0, 0.05).toFixed(2);
      }
      if (trafficOcrRecalWQualityEl) {
        trafficOcrRecalWQualityEl.value = clampNumber(data.ocr_recal_w_quality, 0.0, 1.0, 0.05).toFixed(2);
      }
      if (trafficOcrRecalMinQualityEl) {
        trafficOcrRecalMinQualityEl.value = clampNumber(data.ocr_recal_min_quality, 0.0, 1.0, 0.18).toFixed(2);
      }
    };

    const loadTrafficConfig = async () => {
      if (!trafficTrackerBackendEl) return;
      try {
        setTrafficTip("正在加载交通 Worker 配置...");
        const res = await apiFetch("/api/worker-config/?scope=traffic");
        applyTrafficResolved(res?.resolved || {});
        setTrafficTip("交通 Worker 配置已加载");
      } catch (error) {
        console.error(error);
        setTrafficTip("加载失败，请稍后重试", "error");
      }
    };

    const saveTrafficConfig = async () => {
      if (!trafficTrackerBackendEl) return;
      if (!isStaff) {
        setTrafficTip("仅管理员可修改交通 Worker 配置", "error");
        return;
      }
      const backend = String(trafficTrackerBackendEl.value || "").trim().toLowerCase();
      const allowed = new Set(["simple_iou", "bytetrack", "botsort"]);
      const trackerBackend = allowed.has(backend) ? backend : "botsort";
      trafficTrackerBackendEl.value = trackerBackend;

      const persist = clampNumber(trafficTrackPersistEl?.value, 0.5, 30.0, 2.0);
      if (trafficTrackPersistEl) trafficTrackPersistEl.value = persist.toFixed(1);
      const sahiH = Math.round(clampNumber(trafficSahiSliceHeightEl?.value, 160, 1600, 640));
      if (trafficSahiSliceHeightEl) trafficSahiSliceHeightEl.value = String(sahiH);
      const sahiW = Math.round(clampNumber(trafficSahiSliceWidthEl?.value, 160, 1600, 640));
      if (trafficSahiSliceWidthEl) trafficSahiSliceWidthEl.value = String(sahiW);
      const sahiOvH = clampNumber(trafficSahiOverlapHeightEl?.value, 0.05, 0.6, 0.25);
      if (trafficSahiOverlapHeightEl) trafficSahiOverlapHeightEl.value = sahiOvH.toFixed(2);
      const sahiOvW = clampNumber(trafficSahiOverlapWidthEl?.value, 0.05, 0.6, 0.25);
      if (trafficSahiOverlapWidthEl) trafficSahiOverlapWidthEl.value = sahiOvW.toFixed(2);
      const ocrConf = clampNumber(trafficOcrConfGateEl?.value, 0.01, 1.0, 0.55);
      if (trafficOcrConfGateEl) trafficOcrConfGateEl.value = ocrConf.toFixed(2);
      const recalWOcr = clampNumber(trafficOcrRecalWOcrEl?.value, 0.0, 1.0, 0.7);
      if (trafficOcrRecalWOcrEl) trafficOcrRecalWOcrEl.value = recalWOcr.toFixed(2);
      const recalWDet = clampNumber(trafficOcrRecalWDetEl?.value, 0.0, 1.0, 0.2);
      if (trafficOcrRecalWDetEl) trafficOcrRecalWDetEl.value = recalWDet.toFixed(2);
      const recalWAssoc = clampNumber(trafficOcrRecalWAssocEl?.value, 0.0, 1.0, 0.05);
      if (trafficOcrRecalWAssocEl) trafficOcrRecalWAssocEl.value = recalWAssoc.toFixed(2);
      const recalWQuality = clampNumber(trafficOcrRecalWQualityEl?.value, 0.0, 1.0, 0.05);
      if (trafficOcrRecalWQualityEl) trafficOcrRecalWQualityEl.value = recalWQuality.toFixed(2);
      const recalMinQ = clampNumber(trafficOcrRecalMinQualityEl?.value, 0.0, 1.0, 0.18);
      if (trafficOcrRecalMinQualityEl) trafficOcrRecalMinQualityEl.value = recalMinQ.toFixed(2);

      const payload = {
        scope: "traffic",
        payload: {
          tracker_backend: trackerBackend,
          track_persist_seconds: persist,
          sahi_enabled: !!(trafficSahiEnabledEl && trafficSahiEnabledEl.checked),
          sahi_slice_height: sahiH,
          sahi_slice_width: sahiW,
          sahi_overlap_height_ratio: sahiOvH,
          sahi_overlap_width_ratio: sahiOvW,
          ocr_conf: ocrConf,
          ocr_recalibrate_enabled: !!(trafficOcrRecalEnabledEl && trafficOcrRecalEnabledEl.checked),
          ocr_recal_w_ocr: recalWOcr,
          ocr_recal_w_det: recalWDet,
          ocr_recal_w_assoc: recalWAssoc,
          ocr_recal_w_quality: recalWQuality,
          ocr_recal_min_quality: recalMinQ,
        },
      };
      try {
        if (trafficSaveBtn) trafficSaveBtn.disabled = true;
        if (trafficReloadBtn) trafficReloadBtn.disabled = true;
        setTrafficTip("正在保存交通 Worker 配置...");
        const res = await postJson("/api/worker-config/", payload);
        applyTrafficResolved(res?.resolved || payload.payload);
        setTrafficTip("交通 Worker 配置保存成功", "success");
      } catch (error) {
        console.error(error);
        setTrafficTip("保存失败，请检查权限或稍后重试", "error");
      } finally {
        if (trafficSaveBtn) trafficSaveBtn.disabled = false;
        if (trafficReloadBtn) trafficReloadBtn.disabled = false;
      }
    };

    const applyEnvironmentResolved = (resolved) => {
      if (!envSahiEnabledEl) return;
      const data = resolved && typeof resolved === "object" ? resolved : {};
      envSahiEnabledEl.checked = toBool(data.sahi_enabled, true);
      if (envSahiSliceHeightEl) {
        envSahiSliceHeightEl.value = String(
          Math.round(clampNumber(data.sahi_slice_height, 160, 1600, 640)),
        );
      }
      if (envSahiSliceWidthEl) {
        envSahiSliceWidthEl.value = String(
          Math.round(clampNumber(data.sahi_slice_width, 160, 1600, 640)),
        );
      }
      if (envSahiOverlapHeightEl) {
        envSahiOverlapHeightEl.value = clampNumber(
          data.sahi_overlap_height_ratio,
          0.05,
          0.6,
          0.25,
        ).toFixed(2);
      }
      if (envSahiOverlapWidthEl) {
        envSahiOverlapWidthEl.value = clampNumber(
          data.sahi_overlap_width_ratio,
          0.05,
          0.6,
          0.25,
        ).toFixed(2);
      }
    };

    const loadEnvironmentConfig = async () => {
      if (!envSahiEnabledEl) return;
      try {
        setEnvTip("正在加载环境 Worker 配置...");
        const res = await apiFetch("/api/worker-config/?scope=environment");
        applyEnvironmentResolved(res?.resolved || {});
        setEnvTip("环境 Worker 配置已加载");
      } catch (error) {
        console.error(error);
        setEnvTip("加载失败，请稍后重试", "error");
      }
    };

    const saveEnvironmentConfig = async () => {
      if (!envSahiEnabledEl) return;
      if (!isStaff) {
        setEnvTip("仅管理员可修改环境 Worker 配置", "error");
        return;
      }
      const sahiH = Math.round(clampNumber(envSahiSliceHeightEl?.value, 160, 1600, 640));
      if (envSahiSliceHeightEl) envSahiSliceHeightEl.value = String(sahiH);
      const sahiW = Math.round(clampNumber(envSahiSliceWidthEl?.value, 160, 1600, 640));
      if (envSahiSliceWidthEl) envSahiSliceWidthEl.value = String(sahiW);
      const sahiOvH = clampNumber(envSahiOverlapHeightEl?.value, 0.05, 0.6, 0.25);
      if (envSahiOverlapHeightEl) envSahiOverlapHeightEl.value = sahiOvH.toFixed(2);
      const sahiOvW = clampNumber(envSahiOverlapWidthEl?.value, 0.05, 0.6, 0.25);
      if (envSahiOverlapWidthEl) envSahiOverlapWidthEl.value = sahiOvW.toFixed(2);

      const payload = {
        scope: "environment",
        payload: {
          sahi_enabled: !!envSahiEnabledEl.checked,
          sahi_slice_height: sahiH,
          sahi_slice_width: sahiW,
          sahi_overlap_height_ratio: sahiOvH,
          sahi_overlap_width_ratio: sahiOvW,
        },
      };
      try {
        if (envSaveBtn) envSaveBtn.disabled = true;
        if (envReloadBtn) envReloadBtn.disabled = true;
        setEnvTip("正在保存环境 Worker 配置...");
        const res = await postJson("/api/worker-config/", payload);
        applyEnvironmentResolved(res?.resolved || payload.payload);
        setEnvTip("环境 Worker 配置保存成功", "success");
      } catch (error) {
        console.error(error);
        setEnvTip("保存失败，请检查权限或稍后重试", "error");
      } finally {
        if (envSaveBtn) envSaveBtn.disabled = false;
        if (envReloadBtn) envReloadBtn.disabled = false;
      }
    };

    const buildQualityRuntimeQuery = (options = {}) => {
      const query = new URLSearchParams();
      const windowValue = String(qualityWindowEl?.value || "24h").trim().toLowerCase();
      query.set("window", windowValue || "24h");
      const deviceValue = String(qualityDeviceEl?.value || "").trim();
      if (deviceValue) query.set("device_id", deviceValue);
      const issueOnly = qualityIssueOnlyEl ? !!qualityIssueOnlyEl.checked : true;
      const alertOnly = qualityAlertOnlyEl ? !!qualityAlertOnlyEl.checked : false;
      if (issueOnly) query.set("issue_only", "1");
      if (alertOnly) query.set("quality_alert_only", "1");
      const limit = Number(options.limit);
      if (Number.isFinite(limit) && limit > 0) {
        query.set("limit", String(Math.round(limit)));
      }
      return query;
    };

    const loadQualityRuntime = async () => {
      if (qualityRefreshBtn) qualityRefreshBtn.disabled = true;
      try {
        setQualityTip("正在加载质量运行态...");
        const query = buildQualityRuntimeQuery({ limit: 80 });
        const payload = await apiFetch(`/api/quality/runtime/?${query.toString()}`);
        const summary = payload?.summary || {};
        if (qualityTotalEl) {
          qualityTotalEl.textContent = String(Number(summary.total || 0));
        }
        if (qualityAlertTotalEl) {
          qualityAlertTotalEl.textContent = String(Number(summary.quality_alert_total || 0));
        }
        updateQualityBadge(summary);
        renderQualityIssues(summary.issues || {});
        renderQualityTable(payload?.items || []);
        const updatedAt = payload?.updated_at ? formatTimeLocal(payload.updated_at) : "--";
        setQualityTip(`质量运行态已更新 · ${updatedAt}`, "success");
      } catch (error) {
        console.error(error);
        updateQualityBadge({ total: 0, quality_alert_total: 0 });
        renderQualityIssues({});
        renderQualityTable([]);
        setQualityTip("加载质量运行态失败，请稍后重试", "error");
      } finally {
        if (qualityRefreshBtn) qualityRefreshBtn.disabled = false;
      }
    };

    const loadIngestSecurity = async ({ manual = false } = {}) => {
      if (!ingestCheckBtn) return;
      try {
        ingestCheckBtn.disabled = true;
        setIngestTip(manual ? "正在执行健康检查..." : "正在加载安全快照...");
        const query = new URLSearchParams({
          record: manual ? "1" : "0",
          source: manual ? "manual_console" : "auto_preview",
        });
        const payload = await apiFetch(`/api/ingest/security-health/?${query.toString()}`);
        renderIngestReadonly(payload?.snapshot || {});
        renderIngestChecks(payload?.checks || []);
        updateIngestBadge(payload?.overall || "");
        const summary = payload?.summary || {};
        const passCount = Number(summary?.pass_count || 0);
        const warnCount = Number(summary?.warn_count || 0);
        const failCount = Number(summary?.fail_count || 0);
        const generatedAt = summary?.generated_at ? formatTimeLocal(summary.generated_at) : "--";
        const tipText = `检查完成：通过 ${passCount} / 警告 ${warnCount} / 失败 ${failCount} · ${generatedAt}`;
        if (String(payload?.overall || "").toLowerCase() === "fail") {
          setIngestTip(tipText, "error");
        } else if (String(payload?.overall || "").toLowerCase() === "warn") {
          setIngestTip(tipText);
        } else {
          setIngestTip(tipText, "success");
        }
        if (manual) {
          await loadIngestHistory();
        }
      } catch (error) {
        console.error(error);
        updateIngestBadge("");
        setIngestTip("安全检查失败，请检查权限或稍后重试", "error");
      } finally {
        ingestCheckBtn.disabled = false;
      }
    };

    const saveConfig = async () => {
      if (!isStaff) {
        setPlatformTip("仅管理员可修改系统配置", "error");
        return;
      }
      let cooldown = Number(cooldownEl.value);
      if (!Number.isFinite(cooldown)) {
        cooldown = 300;
      }
      cooldown = Math.max(0, Math.min(3600, Math.round(cooldown)));
      cooldownEl.value = String(cooldown);
      let qualityMinIssues = Number(qualityMinIssuesEl?.value);
      if (!Number.isFinite(qualityMinIssues)) {
        qualityMinIssues = 1;
      }
      qualityMinIssues = Math.max(1, Math.min(10, Math.round(qualityMinIssues)));
      if (qualityMinIssuesEl) qualityMinIssuesEl.value = String(qualityMinIssues);
      let qualityCooldown = Number(qualityCooldownEl?.value);
      if (!Number.isFinite(qualityCooldown)) {
        qualityCooldown = 180;
      }
      qualityCooldown = Math.max(10, Math.min(3600, Math.round(qualityCooldown)));
      if (qualityCooldownEl) qualityCooldownEl.value = String(qualityCooldown);
      let eventRuleWindow = Number(eventRuleWindowEl?.value);
      if (!Number.isFinite(eventRuleWindow)) {
        eventRuleWindow = 60;
      }
      eventRuleWindow = Math.max(1, Math.min(3600, Math.round(eventRuleWindow)));
      if (eventRuleWindowEl) eventRuleWindowEl.value = String(eventRuleWindow);
      let eventRuleEscalateThreshold = Number(eventRuleEscalateThresholdEl?.value);
      if (!Number.isFinite(eventRuleEscalateThreshold)) {
        eventRuleEscalateThreshold = 3;
      }
      eventRuleEscalateThreshold = Math.max(1, Math.min(50, Math.round(eventRuleEscalateThreshold)));
      if (eventRuleEscalateThresholdEl) {
        eventRuleEscalateThresholdEl.value = String(eventRuleEscalateThreshold);
      }
      let eventRuleMaxLevel = Number(eventRuleMaxLevelEl?.value);
      if (!Number.isFinite(eventRuleMaxLevel)) {
        eventRuleMaxLevel = 3;
      }
      eventRuleMaxLevel = Math.max(1, Math.min(3, Math.round(eventRuleMaxLevel)));
      if (eventRuleMaxLevelEl) eventRuleMaxLevelEl.value = String(eventRuleMaxLevel);
      const eventRuleTypes = normalizeEventRuleTypes(eventRuleEventTypesEl?.value);
      if (eventRuleEventTypesEl) {
        eventRuleEventTypesEl.value = eventRuleTypes.join(",");
      }
      const payload = {
        scope: "platform",
        payload: {
          module_runtime_alert_enabled: !!enabledEl.checked,
          module_runtime_alert_cooldown_seconds: cooldown,
          module_runtime_emit_recovery: !!recoveryEl.checked,
          quality_alert_enabled: !!(qualityEnabledEl && qualityEnabledEl.checked),
          quality_alert_min_issues: qualityMinIssues,
          quality_alert_cooldown_seconds: qualityCooldown,
          event_rule_enabled: eventRuleEnabledEl ? !!eventRuleEnabledEl.checked : true,
          event_rule_suppress_enabled: eventRuleSuppressEnabledEl
            ? !!eventRuleSuppressEnabledEl.checked
            : true,
          event_rule_window_seconds: eventRuleWindow,
          event_rule_escalate_enabled: eventRuleEscalateEnabledEl
            ? !!eventRuleEscalateEnabledEl.checked
            : true,
          event_rule_escalate_threshold: eventRuleEscalateThreshold,
          event_rule_max_level: eventRuleMaxLevel,
          event_rule_use_identity: eventRuleUseIdentityEl ? !!eventRuleUseIdentityEl.checked : true,
          event_rule_event_types: eventRuleTypes,
        },
      };
      try {
        platformSaveBtn.disabled = true;
        platformReloadBtn.disabled = true;
        setPlatformTip("正在保存配置...");
        const res = await postJson("/api/worker-config/", payload);
        applyResolved(res?.resolved || payload.payload);
        setPlatformTip("保存成功", "success");
      } catch (error) {
        console.error(error);
        setPlatformTip("保存失败，请检查权限或稍后重试", "error");
      } finally {
        platformSaveBtn.disabled = false;
        platformReloadBtn.disabled = false;
      }
    };

    if (!isStaff) {
      [
        enabledEl,
        cooldownEl,
        recoveryEl,
        qualityEnabledEl,
        qualityMinIssuesEl,
        qualityCooldownEl,
        eventRuleEnabledEl,
        eventRuleSuppressEnabledEl,
        eventRuleWindowEl,
        eventRuleEscalateEnabledEl,
        eventRuleEscalateThresholdEl,
        eventRuleMaxLevelEl,
        eventRuleUseIdentityEl,
        eventRuleEventTypesEl,
        platformSaveBtn,
        platformReloadBtn,
        trafficTrackerBackendEl,
        trafficTrackPersistEl,
        trafficSahiEnabledEl,
        trafficSahiSliceHeightEl,
        trafficSahiSliceWidthEl,
        trafficSahiOverlapHeightEl,
        trafficSahiOverlapWidthEl,
        trafficOcrConfGateEl,
        trafficOcrRecalEnabledEl,
        trafficOcrRecalWOcrEl,
        trafficOcrRecalWDetEl,
        trafficOcrRecalWAssocEl,
        trafficOcrRecalWQualityEl,
        trafficOcrRecalMinQualityEl,
        trafficSaveBtn,
        trafficReloadBtn,
        envSahiEnabledEl,
        envSahiSliceHeightEl,
        envSahiSliceWidthEl,
        envSahiOverlapHeightEl,
        envSahiOverlapWidthEl,
        envSaveBtn,
        envReloadBtn,
      ].forEach((el) => {
        if (el) el.disabled = true;
      });
      setPlatformTip("仅管理员可编辑该配置", "error");
      if (ingestCheckBtn) ingestCheckBtn.disabled = true;
      if (ingestHistoryFilterEl) ingestHistoryFilterEl.disabled = true;
      if (ingestHistoryIssuesOnlyEl) ingestHistoryIssuesOnlyEl.disabled = true;
      if (ingestHistoryRefreshBtn) ingestHistoryRefreshBtn.disabled = true;
      if (ingestHistoryMoreBtn) ingestHistoryMoreBtn.disabled = true;
      setIngestTip("仅管理员可执行安全检查", "error");
    }

    if (!platformSaveBtn.dataset.bound) {
      platformSaveBtn.dataset.bound = "1";
      platformSaveBtn.addEventListener("click", () => {
        saveConfig();
      });
    }
    if (!platformReloadBtn.dataset.bound) {
      platformReloadBtn.dataset.bound = "1";
      platformReloadBtn.addEventListener("click", () => {
        loadConfig();
      });
    }
    if (trafficSaveBtn && !trafficSaveBtn.dataset.bound) {
      trafficSaveBtn.dataset.bound = "1";
      trafficSaveBtn.addEventListener("click", () => {
        saveTrafficConfig();
      });
    }
    if (trafficReloadBtn && !trafficReloadBtn.dataset.bound) {
      trafficReloadBtn.dataset.bound = "1";
      trafficReloadBtn.addEventListener("click", () => {
        loadTrafficConfig();
      });
    }
    if (envSaveBtn && !envSaveBtn.dataset.bound) {
      envSaveBtn.dataset.bound = "1";
      envSaveBtn.addEventListener("click", () => {
        saveEnvironmentConfig();
      });
    }
    if (envReloadBtn && !envReloadBtn.dataset.bound) {
      envReloadBtn.dataset.bound = "1";
      envReloadBtn.addEventListener("click", () => {
        loadEnvironmentConfig();
      });
    }
    if (qualityRefreshBtn && !qualityRefreshBtn.dataset.bound) {
      qualityRefreshBtn.dataset.bound = "1";
      qualityRefreshBtn.addEventListener("click", () => {
        loadQualityRuntime();
      });
    }
    if (qualityExportBtn && !qualityExportBtn.dataset.bound) {
      qualityExportBtn.dataset.bound = "1";
      qualityExportBtn.addEventListener("click", () => {
        const query = buildQualityRuntimeQuery({ limit: 2000 });
        window.location.href = `/api/quality/runtime/export/?${query.toString()}`;
      });
    }
    [qualityWindowEl, qualityDeviceEl, qualityIssueOnlyEl, qualityAlertOnlyEl]
      .filter(Boolean)
      .forEach((el) => {
        if (el.dataset.bound) return;
        el.dataset.bound = "1";
        const eventName = el.tagName === "INPUT" && String(el.type).toLowerCase() === "text" ? "change" : "change";
        el.addEventListener(eventName, () => {
          loadQualityRuntime();
        });
      });
    if (ingestCheckBtn && !ingestCheckBtn.dataset.bound) {
      ingestCheckBtn.dataset.bound = "1";
      ingestCheckBtn.addEventListener("click", () => {
        loadIngestSecurity({ manual: true });
      });
    }
    if (ingestHistoryRefreshBtn && !ingestHistoryRefreshBtn.dataset.bound) {
      ingestHistoryRefreshBtn.dataset.bound = "1";
      ingestHistoryRefreshBtn.addEventListener("click", () => {
        loadIngestHistory();
      });
    }
    if (ingestHistoryFilterEl && !ingestHistoryFilterEl.dataset.bound) {
      ingestHistoryFilterEl.dataset.bound = "1";
      ingestHistoryFilterEl.addEventListener("change", () => {
        loadIngestHistory();
      });
    }
    if (ingestHistoryIssuesOnlyEl && !ingestHistoryIssuesOnlyEl.dataset.bound) {
      ingestHistoryIssuesOnlyEl.dataset.bound = "1";
      ingestHistoryIssuesOnlyEl.addEventListener("change", () => {
        renderIngestHistory(ingestHistoryState.items);
      });
    }
    if (ingestHistoryMoreBtn && !ingestHistoryMoreBtn.dataset.bound) {
      ingestHistoryMoreBtn.dataset.bound = "1";
      ingestHistoryMoreBtn.addEventListener("click", () => {
        loadIngestHistory({ append: true });
      });
    }
    if (ingestHistoryEl && !ingestHistoryEl.dataset.bound) {
      ingestHistoryEl.dataset.bound = "1";
      ingestHistoryEl.addEventListener("click", async (event) => {
        const button = event.target.closest(".ingest-copy-advice");
        if (!button) return;
        const logId = Number(button.dataset.logId || 0);
        const text = ingestAdviceMap.get(logId) || "";
        if (!text) {
          setIngestTip("无可复制建议", "error");
          return;
        }
        try {
          const ok = await copyPlainText(text);
          if (ok) {
            const previousText = button.textContent;
            button.textContent = "已复制";
            button.disabled = true;
            setTimeout(() => {
              button.textContent = previousText || "复制建议";
              button.disabled = false;
            }, 1200);
            setIngestTip("已复制修复建议", "success");
          } else {
            setIngestTip("复制失败，请手动复制", "error");
          }
        } catch (error) {
          console.error(error);
          setIngestTip("复制失败，请稍后重试", "error");
        }
      });
    }

    loadConfig();
    loadTrafficConfig();
    loadEnvironmentConfig();
    loadQualityRuntime();
    if (ingestCheckBtn && isStaff) {
      loadIngestSecurity({ manual: false });
      loadIngestHistory();
    }
  };

  const init = async () => {
    try {
      if (page === "home") await renderHome();
      if (page === "dashboard") await renderDashboard();
      if (page === "devices") await renderDashboard();
      if (page === "devices") await renderDevices();
      if (page === "devices") initDevicesAutoRefresh();
      if (page === "alerts") await renderAlerts();
      if (page === "storage") await renderStorage();
      if (page === "gis") await renderGIS();
      if (page === "drone") await renderDrone();
      if (page === "users") await renderUsers();
      if (page === "system-config") initSystemConfig();
      if (page === "traffic") initTrafficStream();
      if (page === "personnel") initPersonnelStream();
      initTrafficStats();
      initModuleRuntime();
      initEventExports();
      initPasswordToggles();
      initNavGroups();
      syncHeroHeights();
      if (!document.body.dataset.heroSyncBound) {
        document.body.dataset.heroSyncBound = "1";
        window.addEventListener("resize", syncHeroHeights);
      }
      if (!document.body.dataset.heroSyncLoadBound) {
        document.body.dataset.heroSyncLoadBound = "1";
        window.addEventListener("load", syncHeroHeights);
      }
      setTimeout(syncHeroHeights, 200);
      bindNavCleanup();
      window.addEventListener("pagehide", () => {
        cleanupStreams();
        stopDevicesAutoRefresh();
        stopDroneTelemetryPolling();
      });
      window.addEventListener("beforeunload", () => {
        cleanupStreams();
        stopDevicesAutoRefresh();
        stopDroneTelemetryPolling();
      });
      window.addEventListener("pageshow", (event) => {
        if (event.persisted) {
          cleanupStreams();
          setTimeout(refreshStreams, 120);
          if (page === "devices") initDevicesAutoRefresh();
        }
      });
      document.addEventListener("visibilitychange", () => {
        if (document.hidden) {
          cleanupStreams();
        } else {
          setTimeout(refreshStreams, 120);
        }
      });
    } catch (error) {
      console.error(error);
    }
  };

  window.addEventListener("DOMContentLoaded", init);
})();
