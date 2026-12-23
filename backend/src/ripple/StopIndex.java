package ripple;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * Nearest-stop lookup over stops.json with a uniform lat/lon grid.
 *
 * <p>Cells are about 500 m; a query scans only the cells its radius can reach, then ranks by
 * haversine distance. Rebuilt automatically when stops.json changes on disk (the export is
 * swapped in hourly), so the API never needs a restart for new data.
 */
final class StopIndex {
    static final double CELL_DEG = 0.0045; // ~500 m of latitude
    static final double EARTH_M = 6_371_000;

    static final class Stop {
        final String id, name;
        final double lat, lon;

        Stop(String id, String name, double lat, double lon) {
            this.id = id;
            this.name = name;
            this.lat = lat;
            this.lon = lon;
        }
    }

    static final class Hit {
        final Stop stop;
        final double distanceM;

        Hit(Stop stop, double distanceM) {
            this.stop = stop;
            this.distanceM = distanceM;
        }
    }

    private final Path file;
    private volatile long loadedMtime = -1;
    private volatile Map<Long, List<Stop>> grid = Collections.emptyMap();
    private volatile int size;
    private volatile Map<String, Stop> byId = Collections.emptyMap();

    StopIndex(Path file) {
        this.file = file;
        refresh();
    }

    int size() {
        refresh();
        return size;
    }

    synchronized void refresh() {
        try {
            long m = Files.getLastModifiedTime(file).toMillis();
            if (m == loadedMtime) return;
            List<Stop> stops = parse(Files.readString(file, StandardCharsets.UTF_8));
            Map<Long, List<Stop>> g = new HashMap<>();
            Map<String, Stop> ids = new HashMap<>();
            for (Stop s : stops) {
                g.computeIfAbsent(key(cell(s.lat), cell(s.lon)), k -> new ArrayList<>()).add(s);
                ids.put(s.id, s);
            }
            grid = g;
            byId = ids;
            size = stops.size();
            loadedMtime = m;
        } catch (IOException e) {
            // keep the last good index: the export folder is briefly absent during a swap
        }
    }

    Stop get(String id) {
        refresh();
        return byId.get(id);
    }

    List<Hit> nearby(double lat, double lon, double radiusM, int limit) {
        refresh();
        int r = (int) Math.ceil(radiusM / (CELL_DEG * 111_000) / Math.max(0.2, Math.cos(Math.toRadians(lat))));
        int ci = cell(lat), cj = cell(lon);
        List<Hit> hits = new ArrayList<>();
        Map<Long, List<Stop>> g = grid;
        for (int i = ci - r; i <= ci + r; i++) {
            for (int j = cj - r; j <= cj + r; j++) {
                List<Stop> cellStops = g.get(key(i, j));
                if (cellStops == null) continue;
                for (Stop s : cellStops) {
                    double d = haversine(lat, lon, s.lat, s.lon);
                    if (d <= radiusM) hits.add(new Hit(s, d));
                }
            }
        }
        hits.sort((a, b) -> Double.compare(a.distanceM, b.distanceM));
        return hits.size() > limit ? hits.subList(0, limit) : hits;
    }

    static int cell(double deg) {
        return (int) Math.floor(deg / CELL_DEG);
    }

    static long key(int i, int j) {
        return ((long) i << 32) ^ (j & 0xffffffffL);
    }

    static double haversine(double lat1, double lon1, double lat2, double lon2) {
        double dLat = Math.toRadians(lat2 - lat1), dLon = Math.toRadians(lon2 - lon1);
        double a = Math.sin(dLat / 2) * Math.sin(dLat / 2)
                + Math.cos(Math.toRadians(lat1)) * Math.cos(Math.toRadians(lat2)) * Math.sin(dLon / 2) * Math.sin(dLon / 2);
        return 2 * EARTH_M * Math.asin(Math.min(1, Math.sqrt(a)));
    }

    /** Parse stops.json: an array of flat objects with string and number values. */
    static List<Stop> parse(String s) {
        List<Stop> out = new ArrayList<>();
        Json j = new Json(s);
        j.expect('[');
        if (j.peek() == ']') return out;
        do {
            Map<String, Object> o = j.object();
            Object id = o.get("stop_id"), name = o.get("stop_name"), lat = o.get("lat"), lon = o.get("lon");
            if (id != null && lat instanceof Double && lon instanceof Double) {
                out.add(new Stop(id.toString(), name == null ? "" : name.toString(), (Double) lat, (Double) lon));
            }
        } while (j.comma());
        j.expect(']');
        return out;
    }

    /** Tiny JSON reader for flat objects; enough for stops.json, no dependency. */
    static final class Json {
        final String s;
        int i;

        Json(String s) {
            this.s = s;
        }

        char peek() {
            while (i < s.length() && Character.isWhitespace(s.charAt(i))) i++;
            if (i >= s.length()) throw new IllegalStateException("unexpected end of JSON");
            return s.charAt(i);
        }

        void expect(char c) {
            if (peek() != c) throw new IllegalStateException("expected '" + c + "' at " + i);
            i++;
        }

        boolean comma() {
            if (peek() == ',') {
                i++;
                return true;
            }
            return false;
        }

        Map<String, Object> object() {
            Map<String, Object> m = new HashMap<>();
            expect('{');
            if (peek() == '}') {
                i++;
                return m;
            }
            do {
                String k = string();
                expect(':');
                m.put(k, value());
            } while (comma());
            expect('}');
            return m;
        }

        Object value() {
            char c = peek();
            if (c == '"') return string();
            if (s.startsWith("null", i)) {
                i += 4;
                return null;
            }
            if (s.startsWith("true", i) || s.startsWith("false", i)) {
                boolean b = s.startsWith("true", i);
                i += b ? 4 : 5;
                return b;
            }
            int st = i;
            while (i < s.length() && "+-0123456789.eE".indexOf(s.charAt(i)) >= 0) i++;
            if (st == i) throw new IllegalStateException("bad value at " + i);
            return Double.parseDouble(s.substring(st, i));
        }

        String string() {
            expect('"');
            StringBuilder sb = new StringBuilder();
            while (true) {
                char c = s.charAt(i++);
                if (c == '"') return sb.toString();
                if (c == '\\') {
                    char e = s.charAt(i++);
                    switch (e) {
                        case 'n': sb.append('\n'); break;
                        case 't': sb.append('\t'); break;
                        case 'r': sb.append('\r'); break;
                        case 'b': sb.append('\b'); break;
                        case 'f': sb.append('\f'); break;
                        case 'u': sb.append((char) Integer.parseInt(s.substring(i, i + 4), 16)); i += 4; break;
                        default: sb.append(e);
                    }
                } else {
                    sb.append(c);
                }
            }
        }
    }
}
