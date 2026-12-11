import datetime
import os
import tempfile
import tkinter as tk
import unittest
from unittest import mock

from tkinter import ttk
from tkcalendar import DateEntry
from test_config_sync import scada


class TrendCalendarTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk display unavailable: {exc}")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.patch = mock.patch.multiple(
            scada,
            APP_DIR=self.temporary.name,
            TREND_HISTORY_DB=os.path.join(self.temporary.name, "TrendHistory.sqlite3"),
        )
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.app = scada.SCADAMainUI.__new__(scada.SCADAMainUI)
        self.app.root = self.root
        self.app.action_curve()
        self.window = self.app._curve_window
        self.addCleanup(self.close_graph)
        self.root.update()
        widgets = list(self.descendants(self.window))
        self.dates = [widget for widget in widgets if isinstance(widget, DateEntry)]
        self.range = next(
            widget for widget in widgets
            if isinstance(widget, ttk.Combobox) and "Custom" in widget.cget("values")
        )
        self.apply = next(
            widget for widget in widgets
            if isinstance(widget, tk.Button) and widget.cget("text") == "Apply"
        )
        self.live = next(
            widget for widget in widgets
            if isinstance(widget, tk.Button) and widget.cget("text") == "Kembali Live"
        )
        self.table = next(
            widget for widget in widgets
            if isinstance(widget, ttk.Treeview) and "timestamp" in widget.cget("columns")
        )
        self.yesterday = datetime.date.today() - datetime.timedelta(days=1)
        connection = scada._trend_history_connect()
        try:
            connection.execute(
                "INSERT INTO trend_samples VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    # Always outside the rolling 24-hour Live view, regardless of time of day.
                    int(datetime.datetime.combine(self.yesterday, datetime.time.min).timestamp()),
                    scada.TREND_DEVICES[0], "192.0.2.10", "ONLINE", 6.25, 12.5, 125, 25, 50,
                ),
            )
            connection.commit()
        finally:
            connection.close()

    @staticmethod
    def descendants(widget):
        for child in widget.winfo_children():
            yield child
            yield from TrendCalendarTests.descendants(child)

    def close_graph(self):
        if self.window.winfo_exists():
            self.window.tk.call(self.window.protocol("WM_DELETE_WINDOW"))

    def wait_for_refresh(self):
        refreshed = tk.BooleanVar(self.root, False)
        self.root.after(1100, refreshed.set, True)
        self.root.wait_variable(refreshed)
        self.root.update()

    def select_calendar_date(self, widget, value):
        widget.event_generate("<ButtonPress-1>", x=5, y=5)
        self.root.update()
        self.assertTrue(widget._calendar.winfo_ismapped())
        widget._calendar.selection_set(value)
        widget._calendar.event_generate("<<CalendarSelected>>")
        self.root.update()

    def test_calendar_dates_survive_refresh_and_apply_reads_selected_history(self):
        self.dates[0].event_generate("<ButtonPress-1>", x=5, y=5)
        self.root.update()
        self.assertTrue(self.dates[0]._calendar.winfo_ismapped())
        self.assertEqual(self.range.get(), "Custom")
        self.wait_for_refresh()
        self.assertTrue(self.dates[0]._calendar.winfo_ismapped())
        self.dates[0]._calendar.selection_set(self.yesterday)
        self.dates[0]._calendar.event_generate("<<CalendarSelected>>")
        self.select_calendar_date(self.dates[1], self.yesterday)
        self.wait_for_refresh()
        self.assertEqual([picker.get_date() for picker in self.dates], [self.yesterday] * 2)
        self.apply.invoke()
        self.root.update()
        rows = [self.table.item(item, "values") for item in self.table.get_children()]
        self.assertEqual([row[0][:10] for row in rows], [self.yesterday.isoformat()])
        self.assertEqual(float(rows[0][3]), 6.25)
        self.wait_for_refresh()
        self.assertEqual([picker.get_date() for picker in self.dates], [self.yesterday] * 2)
        self.live.invoke()
        self.root.update()
        self.assertEqual(self.dates[1].get_date(), datetime.date.today())
        self.assertEqual(self.live.cget("state"), "disabled")
        self.assertEqual(self.table.get_children(), ())

    def test_reversed_dates_warn_without_rewriting_user_selection(self):
        self.select_calendar_date(self.dates[0], datetime.date.today())
        self.select_calendar_date(self.dates[1], self.yesterday)
        with mock.patch.object(scada.messagebox, "showwarning") as warning:
            self.apply.invoke()
        warning.assert_called_once()
        self.assertEqual(self.dates[0].get_date(), datetime.date.today())
        self.assertEqual(self.dates[1].get_date(), self.yesterday)


if __name__ == "__main__":
    unittest.main()
