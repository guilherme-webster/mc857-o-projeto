"""Marcacao de corrida molhada pelo ritmo e taxas de abandono (issue #120)."""

import sqlite3
import unittest

from scripts.analyze_wet_incidents import classify, load_entries, pace_ratios, rates


def _database():
    """Um circuito, 2010-2016; 2013 tem ritmo 11% mais lento e mais batidas."""

    con = sqlite3.connect(":memory:")
    con.executescript(
        """
        create table races (race_id int, season int, circuit_id text, name text);
        create table statuses (status_id int, description text);
        create table race_results (race_id int, laps_completed int,
                                   fastest_lap_time_ms int, status_id int);
        insert into statuses values (1, 'Finished'), (2, 'Accident'), (3, 'Collision');
        """
    )
    for race_id, season in enumerate(range(2010, 2017), start=1):
        con.execute("insert into races values (?, ?, 'c1', 'Teste Grand Prix')", (race_id, season))
        pace = 100_000 if season == 2013 else 90_000
        statuses = [2, 2, 3] if season == 2013 else [2]
        for car in range(10):
            status = statuses[car] if car < len(statuses) else 1
            laps = 30 if status != 1 else 50
            con.execute("insert into race_results values (?, ?, ?, ?)",
                        (race_id, laps, pace + 100 * car, status))
    return con


class WetIncidentsTest(unittest.TestCase):
    def test_slow_race_is_wet_and_counts_its_crashes(self):
        entries, meta = load_entries(_database(), 2004, 2024)
        wet, dry = classify(pace_ratios(entries, meta), meta, 1.07, 1.03)
        self.assertEqual([meta[r][0] for r in wet], [2013])
        self.assertEqual(len(dry), 6)
        w = rates(entries, wet)
        self.assertEqual((w["solo"], w["collision"]), (2, 1))
        self.assertAlmostEqual(w["solo_per_1000_laps"], 1000 * 2 / (3 * 30 + 7 * 50))

    def test_layout_changes_are_not_rain(self):
        meta = {1: (2010, "c3", "Bahrain Grand Prix"), 2: (2010, "c9", "Outro Grand Prix")}
        wet, _ = classify({1: 1.25, 2: 1.25}, meta, 1.07, 1.03)
        self.assertEqual(wet, [2])


if __name__ == "__main__":
    unittest.main()
