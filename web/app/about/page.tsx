import type { Metadata } from "next";
import Link from "next/link";

export const metadata: Metadata = { title: "About" };

export default function AboutPage() {
  return (
    <div className="page">
      <div className="prose">
        <div className="page-head">
          <h1>How Ripple works</h1>
          <p>
            When a crash is reported in Austin, Ripple predicts which streets will slow down, how late each bus will be, and
            when things will return to normal.
          </p>
        </div>

        <h2>What you see</h2>
        <ul>
          <li>
            <strong>
              <Link href="/">My stop</Link>
            </strong>
            : when your bus will really come, as a range like &ldquo;9 to 14 min late&rdquo;, with CapMetro&rsquo;s own
            estimate beside it, plus a warning if a crash is ahead and a faster bus nearby if there is one.
          </li>
          <li>
            <strong>
              <Link href="/map/">Live map</Link>
            </strong>
            : streets colored by how their speed compares with normal for that hour, and active crashes ranked by the delay
            they cause. The delay is measured in bus-minutes (extra minutes × buses slowed), because the public feeds have
            no ridership counts.
          </li>
          <li>
            <strong>
              <Link href="/scoreboard/">Scoreboard</Link>
            </strong>
            : Ripple&rsquo;s error against CapMetro&rsquo;s on the same buses, day by day, including the days Ripple loses.
          </li>
        </ul>

        <h2>How a prediction is made</h2>
        <ol className="steps">
          <li>
            <strong>Street speeds from bus GPS.</strong> Austin has no public live road-speed feed, so Ripple works speeds out
            from where CapMetro&rsquo;s buses are every 15 seconds. Each GPS point is snapped to the right street, and the
            time spent at stops is taken out.
          </li>
          <li>
            <strong>Filling the gaps.</strong> Most streets have no bus on them at any moment. Ripple fills them in from
            connected streets and marks them as filled in. On the map they&rsquo;re dashed.
          </li>
          <li>
            <strong>Forecasting.</strong> Speeds are forecast 15, 30 and 60 minutes ahead using the last hour of speeds, the
            time of day, the weather and nearby crashes.
          </li>
          <li>
            <strong>Crash duration.</strong> A model trained on the city&rsquo;s crash reports since 2017 estimates how long
            each crash will last.
          </li>
          <li>
            <strong>Arrival time.</strong> Travel time is added up over each street left on the bus&rsquo;s route, using the
            speed forecast for when the bus gets there, plus the usual time spent at each stop.
          </li>
          <li>
            <strong>An honest range.</strong> Every prediction comes with an 80% range. Each day Ripple checks how often the
            bus really came inside it, widens the range after too many misses, and narrows it when it&rsquo;s too safe.
          </li>
        </ol>

        <h2>Keeping the results honest</h2>
        <ul>
          <li>Models train on earlier weeks and are scored on later ones, never on a random mix.</li>
          <li>Every live prediction is saved before the bus arrives, so none can be adjusted afterward.</li>
          <li>Results for normal traffic and for crashes are reported separately.</li>
          <li>If Ripple&rsquo;s bus data is more than 2 minutes old, the site shows CapMetro&rsquo;s estimate and says so.</li>
        </ul>

        <h2>Please note</h2>
        <p>
          Ripple&rsquo;s predictions are estimates. They don&rsquo;t come from CapMetro or the City of Austin, and you
          shouldn&rsquo;t use them in an emergency. CapMetro can change or end its data feeds at any time. Ripple is an
          independent student project and isn&rsquo;t affiliated with or endorsed by CapMetro.
        </p>

        <h2>Data</h2>
        <ul>
          <li>CapMetro vehicle positions, trip updates and schedule (GTFS and GTFS Realtime), used under CapMetro&rsquo;s open data terms</li>
          <li>City of Austin real-time traffic incident reports and road condition sensors</li>
          <li>Weather at Austin&ndash;Bergstrom airport</li>
          <li>Street network &copy; OpenStreetMap contributors. Basemap by OpenFreeMap.</li>
        </ul>
      </div>
    </div>
  );
}
