package ripple;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.nio.file.attribute.FileTime;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import java.util.concurrent.Semaphore;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.LongAdder;
import java.util.regex.Pattern;
import java.util.zip.GZIPOutputStream;

/**
 * Read-only HTTP API over Ripple's export folder (data/export/v1).
 *
 * <p>The Python side writes the export (hourly refresh + the 15 s live loop, every file
 * written atomically and validated against schemas/); this server only reads it, so it
 * can be scaled out or restarted without touching training or serving. JDK only: no
 * framework, no dependencies.
 *
 * <pre>
 *   GET /v1/health                       live loop status + data freshness (503 if stale)
 *   GET /v1/stops                        all stops
 *   GET /v1/stops/nearby?lat=&lon=&radius_m=&limit=   nearest stops (grid index)
 *   GET /v1/stops/{stop_id}/arrivals     next buses at a stop: Ripple vs CapMetro + range
 *   GET /v1/scoreboard                   held-out accuracy vs CapMetro
 *   GET /v1/arrivals/{stop_id}           same as /v1/stops/{stop_id}/arrivals
 *   GET /v1/incidents                    active crashes with expected clear time
 *   GET /v1/speeds                       street speeds now (GeoJSON)
 *   GET /v1/forecast/{segment_id}        speed forecast for one street segment
 *   GET /v1/stream                       server-sent events: one event per live tick
 *   GET /metrics                         Prometheus text: requests, errors, latency
 * </pre>
 *
 * Responses carry ETag (file mtime + size) and honour If-None-Match, are gzipped when the
 * client accepts it, and allow CORS GETs so the website can call the API directly.
 */
public final class ApiServer {
    static final Pattern STOP_ID = Pattern.compile("[A-Za-z0-9_\\-]{1,32}");
    static final double STALE_AFTER_S = 120;
    static final Pattern SEGMENT_ID = Pattern.compile("[A-Za-z0-9_\\-]{1,96}");
    static final int MAX_STREAMS = 64;
    static final Pattern EXPORT_FILE =
            Pattern.compile("(?:(?:arrivals|forecast)/)?[A-Za-z0-9_\\-]{1,96}\\.(?:json|geojson)");
    static final int STREAM_MAX_S = Integer.getInteger("ripple.streamMaxS", 600);
    static final int STREAM_POLL_MS = 500;
    static final Pattern STATUS_OK = Pattern.compile("\"status\"\\s*:\\s*\"ok\"");

    final Path root;
    final StopIndex stops;
    final Metrics metrics = new Metrics();
    final Semaphore streams = new Semaphore(MAX_STREAMS);

    ApiServer(Path root) {
        this.root = root;
        this.stops = new StopIndex(root.resolve("stops.json"));
    }

    // ------------------------------------------------------------------ routing
    void handle(HttpExchange ex) throws IOException {
        long t0 = System.nanoTime();
        String route = "unknown";
        int status = 500;
        try {
            if (!"GET".equals(ex.getRequestMethod()) && !"HEAD".equals(ex.getRequestMethod())) {
                status = send(ex, 405, json("error", "method not allowed"), null);
                return;
            }
            String path = ex.getRequestURI().getPath();
            String[] p = path.replaceAll("/+$", "").split("/");
            if (path.equals("/metrics")) {
                route = "metrics";
                status = send(ex, 200, metrics.render().getBytes(StandardCharsets.UTF_8), null,
                        "text/plain; version=0.0.4");
            } else if (path.equals("/v1/health")) {
                route = "health";
                status = health(ex);
            } else if (path.equals("/v1/stops")) {
                route = "stops";
                status = file(ex, "stops.json");
            } else if (path.equals("/v1/stops/nearby")) {
                route = "nearby";
                status = nearby(ex);
            } else if ((p.length == 5 && p[1].equals("v1") && p[2].equals("stops") && p[4].equals("arrivals"))
                    || (p.length == 4 && p[1].equals("v1") && p[2].equals("arrivals"))) {
                route = "arrivals";
                String id = p[3].endsWith(".json") ? p[3].substring(0, p[3].length() - 5) : p[3];
                if (!STOP_ID.matcher(id).matches()) { // also blocks path traversal
                    status = send(ex, 400, json("error", "bad stop id"), null);
                } else if (Files.exists(root.resolve("arrivals/" + id + ".json"))) {
                    status = file(ex, "arrivals/" + id + ".json");
                } else if (stops.get(id) != null) { // a real stop with no bus coming now
                    StopIndex.Stop st = stops.get(id);
                    status = send(ex, 200, ("{\"stop_id\":" + quote(st.id) + ",\"stop_name\":" + quote(st.name)
                            + ",\"arrivals\":[]}").getBytes(StandardCharsets.UTF_8), null);
                } else {
                    status = send(ex, 404, json("error", "unknown stop"), null);
                }
            } else if (path.equals("/v1/scoreboard")) {
                route = "scoreboard";
                status = file(ex, "scoreboard.json");
            } else if (path.equals("/v1/incidents")) {
                route = "incidents";
                status = file(ex, "incidents.json");
            } else if (path.equals("/v1/speeds")) {
                route = "speeds";
                status = file(ex, "speeds.geojson", "application/geo+json");
            } else if (p.length == 4 && p[1].equals("v1") && p[2].equals("forecast")) {
                route = "forecast";
                String seg = (p[3].endsWith(".json") ? p[3].substring(0, p[3].length() - 5) : p[3])
                        .replace(':', '_'); // file names use _ for the id's :
                status = SEGMENT_ID.matcher(seg).matches() ? file(ex, "forecast/" + seg + ".json")
                        : send(ex, 400, json("error", "bad segment id"), null);
            } else if (path.equals("/v1/stream")) {
                route = "stream";
                status = stream(ex);
            } else if (path.startsWith("/v1/") && EXPORT_FILE.matcher(path.substring(4)).matches()
                    && !path.contains("..")) {
                // the website's static-file layout (stops.json, arrivals/{id}.json, ...), so the
                // site can use the API as its data URL and get the 15 s arrivals directly
                String rel = path.substring(4);
                route = rel.startsWith("arrivals/") ? "arrivals" : "file";
                String stopId = rel.startsWith("arrivals/") ? rel.substring(9, rel.length() - 5) : null;
                if (stopId != null && !Files.exists(root.resolve(rel)) && stops.get(stopId) != null) {
                    StopIndex.Stop st = stops.get(stopId);
                    status = send(ex, 200, ("{\"stop_id\":" + quote(st.id) + ",\"stop_name\":" + quote(st.name)
                            + ",\"arrivals\":[]}").getBytes(StandardCharsets.UTF_8), null);
                } else {
                    status = file(ex, rel, rel.endsWith(".geojson") ? "application/geo+json"
                            : "application/json; charset=utf-8");
                }
            } else {
                status = send(ex, 404, json("error", "no such endpoint"), null);
            }
        } catch (IllegalArgumentException e) {
            status = send(ex, 400, json("error", e.getMessage()), null);
        } catch (Exception e) {
            status = send(ex, 500, json("error", "internal error"), null);
        } finally {
            metrics.record(route, status, System.nanoTime() - t0);
            ex.close();
        }
    }

    int file(HttpExchange ex, String rel) throws IOException {
        return file(ex, rel, "application/json; charset=utf-8");
    }

    /** Serve an export file with ETag/304 and gzip. */
    int file(HttpExchange ex, String rel, String type) throws IOException {
        Path f = root.resolve(rel).normalize();
        if (!f.startsWith(root)) return send(ex, 400, json("error", "bad path"), null);
        byte[] body;
        FileTime mtime;
        try {
            // read then stat: the folder may be swapped between, in which case the tag is
            // merely conservative (a later request revalidates)
            body = Files.readAllBytes(f);
            mtime = Files.getLastModifiedTime(f);
        } catch (NoSuchFileException e) {
            return send(ex, 404, json("error", "not found: " + rel), null);
        }
        String etag = "\"" + Long.toHexString(mtime.toMillis()) + "-" + Long.toHexString(body.length) + "\"";
        if (etag.equals(ex.getRequestHeaders().getFirst("If-None-Match"))) {
            ex.getResponseHeaders().set("ETag", etag);
            ex.sendResponseHeaders(304, -1);
            return 304;
        }
        return send(ex, 200, body, etag, type);
    }

    /**
     * Server-sent events: pushes live.json each time the live loop writes a new one (every
     * ~15 s), with a heartbeat comment in between so proxies keep the connection open.
     * Streams end after STREAM_MAX_S; EventSource clients reconnect on their own. At most
     * MAX_STREAMS at once, so streams cannot starve normal requests.
     */
    int stream(HttpExchange ex) throws IOException {
        if (!streams.tryAcquire()) return send(ex, 503, json("error", "too many streams"), null);
        try {
            var h = ex.getResponseHeaders();
            h.set("Content-Type", "text/event-stream");
            h.set("Cache-Control", "no-cache");
            h.set("Access-Control-Allow-Origin", "*");
            ex.sendResponseHeaders(200, 0); // chunked
            Path live = root.resolve("live.json");
            long last = -1, lastBeat = System.currentTimeMillis();
            long end = System.currentTimeMillis() + STREAM_MAX_S * 1000L;
            OutputStream os = ex.getResponseBody();
            os.write("retry: 3000\n\n".getBytes(StandardCharsets.UTF_8));
            os.flush();
            while (System.currentTimeMillis() < end) {
                long m = Files.exists(live) ? Files.getLastModifiedTime(live).toMillis() : -1;
                if (m != last && m != -1) {
                    String data = Files.readString(live).replace("\n", "");
                    os.write(("event: tick\nid: " + m + "\ndata: " + data + "\n\n").getBytes(StandardCharsets.UTF_8));
                    os.flush();
                    last = m;
                    lastBeat = System.currentTimeMillis();
                } else if (System.currentTimeMillis() - lastBeat > 15_000) {
                    os.write(": keep-alive\n\n".getBytes(StandardCharsets.UTF_8));
                    os.flush();
                    lastBeat = System.currentTimeMillis();
                }
                Thread.sleep(STREAM_POLL_MS);
            }
            os.close();
            return 200;
        } catch (IOException e) {
            return 200; // client went away
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return 200;
        } finally {
            streams.release();
        }
    }

    int health(HttpExchange ex) throws IOException {
        Path live = root.resolve("live.json");
        if (!Files.exists(live)) {
            return send(ex, 503, json("status", "no live loop output"), null);
        }
        String s = Files.readString(live);
        double ageS = (System.currentTimeMillis() - Files.getLastModifiedTime(live).toMillis()) / 1000.0;
        boolean stale = ageS > STALE_AFTER_S || !STATUS_OK.matcher(s).find();
        String body = "{\"status\":\"" + (stale ? "stale" : "ok") + "\",\"live_json_age_s\":"
                + String.format(Locale.ROOT, "%.1f", ageS) + ",\"stops_indexed\":" + stops.size()
                + ",\"live\":" + s + "}";
        return send(ex, stale ? 503 : 200, body.getBytes(StandardCharsets.UTF_8), null);
    }

    int nearby(HttpExchange ex) throws IOException {
        Map<String, String> q = query(ex.getRequestURI());
        double lat = num(q, "lat", Double.NaN, -90, 90);
        double lon = num(q, "lon", Double.NaN, -180, 180);
        double radius = num(q, "radius_m", 400, 1, 5000);
        int limit = (int) num(q, "limit", 10, 1, 100);
        StringBuilder sb = new StringBuilder("{\"stops\":[");
        List<StopIndex.Hit> hits = stops.nearby(lat, lon, radius, limit);
        for (int i = 0; i < hits.size(); i++) {
            StopIndex.Hit h = hits.get(i);
            if (i > 0) sb.append(',');
            sb.append("{\"stop_id\":").append(quote(h.stop.id)).append(",\"stop_name\":").append(quote(h.stop.name))
                    .append(",\"lat\":").append(h.stop.lat).append(",\"lon\":").append(h.stop.lon)
                    .append(",\"distance_m\":").append(Math.round(h.distanceM)).append('}');
        }
        sb.append("]}");
        return send(ex, 200, sb.toString().getBytes(StandardCharsets.UTF_8), null);
    }

    // ------------------------------------------------------------------ helpers
    int send(HttpExchange ex, int status, byte[] body, String etag) throws IOException {
        return send(ex, status, body, etag, "application/json; charset=utf-8");
    }

    int send(HttpExchange ex, int status, byte[] body, String etag, String type) throws IOException {
        var h = ex.getResponseHeaders();
        h.set("Content-Type", type);
        h.set("Access-Control-Allow-Origin", "*");
        h.set("Cache-Control", "no-cache"); // revalidate with ETag: data changes every 15 s
        if (etag != null) h.set("ETag", etag);
        String enc = ex.getRequestHeaders().getFirst("Accept-Encoding");
        if (enc != null && enc.contains("gzip") && body.length > 1024) {
            ByteArrayOutputStream bos = new ByteArrayOutputStream(body.length / 4);
            try (GZIPOutputStream gz = new GZIPOutputStream(bos)) {
                gz.write(body);
            }
            body = bos.toByteArray();
            h.set("Content-Encoding", "gzip");
        }
        boolean head = "HEAD".equals(ex.getRequestMethod());
        ex.sendResponseHeaders(status, head ? -1 : body.length);
        if (!head) {
            try (OutputStream os = ex.getResponseBody()) {
                os.write(body);
            }
        }
        return status;
    }

    static Map<String, String> query(URI uri) {
        Map<String, String> m = new HashMap<>();
        String raw = uri.getRawQuery();
        if (raw == null) return m;
        for (String kv : raw.split("&")) {
            int i = kv.indexOf('=');
            if (i > 0) m.put(URLDecoder.decode(kv.substring(0, i), StandardCharsets.UTF_8),
                    URLDecoder.decode(kv.substring(i + 1), StandardCharsets.UTF_8));
        }
        return m;
    }

    static double num(Map<String, String> q, String k, double dflt, double lo, double hi) {
        String v = q.get(k);
        if (v == null) {
            if (Double.isNaN(dflt)) throw new IllegalArgumentException("missing " + k);
            return dflt;
        }
        double d;
        try {
            d = Double.parseDouble(v);
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(k + " is not a number");
        }
        if (!(d >= lo && d <= hi)) throw new IllegalArgumentException(k + " out of range [" + lo + ", " + hi + "]");
        return d;
    }

    static byte[] json(String k, String v) {
        return ("{" + quote(k) + ":" + quote(v) + "}").getBytes(StandardCharsets.UTF_8);
    }

    static String quote(String s) {
        StringBuilder sb = new StringBuilder("\"");
        for (char c : s.toCharArray()) {
            if (c == '"' || c == '\\') sb.append('\\').append(c);
            else if (c < 0x20) sb.append(String.format("\\u%04x", (int) c));
            else sb.append(c);
        }
        return sb.append('"').toString();
    }

    // ------------------------------------------------------------------ metrics
    static final class Metrics {
        final Map<String, LongAdder> counts = new ConcurrentHashMap<>();
        final Map<String, LongAdder> nanos = new ConcurrentHashMap<>();
        // latency histogram buckets (seconds), cumulative as Prometheus expects
        static final double[] BUCKETS = {0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1};
        final Map<String, long[]> hist = new ConcurrentHashMap<>();
        final AtomicLong started = new AtomicLong(System.currentTimeMillis());

        void record(String route, int status, long ns) {
            counts.computeIfAbsent(route + "|" + status, k -> new LongAdder()).increment();
            if (route.equals("stream")) return; // minutes-long by design: keep it out of latency
            nanos.computeIfAbsent(route, k -> new LongAdder()).add(ns);
            long[] h = hist.computeIfAbsent(route, k -> new long[BUCKETS.length + 1]);
            double s = ns / 1e9;
            synchronized (h) {
                for (int i = 0; i < BUCKETS.length; i++) if (s <= BUCKETS[i]) h[i]++;
                h[BUCKETS.length]++; // +Inf
            }
        }

        String render() {
            StringBuilder sb = new StringBuilder();
            sb.append("# TYPE ripple_api_requests_total counter\n");
            counts.forEach((k, v) -> {
                String[] rs = k.split("\\|");
                sb.append("ripple_api_requests_total{route=\"").append(rs[0]).append("\",status=\"").append(rs[1])
                        .append("\"} ").append(v.sum()).append('\n');
            });
            sb.append("# TYPE ripple_api_request_seconds histogram\n");
            hist.forEach((route, h) -> {
                synchronized (h) {
                    for (int i = 0; i < BUCKETS.length; i++) {
                        sb.append("ripple_api_request_seconds_bucket{route=\"").append(route).append("\",le=\"")
                                .append(BUCKETS[i]).append("\"} ").append(h[i]).append('\n');
                    }
                    sb.append("ripple_api_request_seconds_bucket{route=\"").append(route).append("\",le=\"+Inf\"} ")
                            .append(h[BUCKETS.length]).append('\n');
                    sb.append("ripple_api_request_seconds_count{route=\"").append(route).append("\"} ")
                            .append(h[BUCKETS.length]).append('\n');
                }
                sb.append("ripple_api_request_seconds_sum{route=\"").append(route).append("\"} ")
                        .append(String.format(Locale.ROOT, "%.6f", nanos.get(route).sum() / 1e9)).append('\n');
            });
            sb.append("# TYPE ripple_api_uptime_seconds gauge\nripple_api_uptime_seconds ")
                    .append((System.currentTimeMillis() - started.get()) / 1000).append('\n');
            return sb.toString();
        }
    }

    // ------------------------------------------------------------------ main
    public static void main(String[] args) throws IOException {
        Path root = Path.of(args.length > 0 ? args[0] : "data/export/v1").toAbsolutePath().normalize();
        int port = args.length > 1 ? Integer.parseInt(args[1]) : 8080;
        // drop a client that has not finished sending its request in 10 s: each holds a thread
        if (System.getProperty("sun.net.httpserver.maxReqTime") == null) {
            System.setProperty("sun.net.httpserver.maxReqTime", "10");
        }
        ApiServer api = new ApiServer(root);
        HttpServer server = HttpServer.create(new InetSocketAddress(InetAddress.getByName(
                System.getenv().getOrDefault("RIPPLE_BIND", "127.0.0.1")), port), 0);
        server.createContext("/", api::handle);
        // each open stream holds a thread, so size the pool for MAX_STREAMS plus normal traffic
        server.setExecutor(Executors.newFixedThreadPool(MAX_STREAMS + Math.max(8, 2 * Runtime.getRuntime().availableProcessors())));
        server.start();
        System.out.println("ripple api on :" + server.getAddress().getPort() + " serving " + root
                + " (" + api.stops.size() + " stops)");
    }
}
