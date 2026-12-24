"""Static accessibility checks for the dashboard's initial HTML."""

import unittest
from html.parser import HTMLParser
from pathlib import Path


class DashboardMarkup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = {}
        self.duplicates = set()
        self.labels = set()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if 'id' in values:
            key = values['id']
            if key in self.ids:
                self.duplicates.add(key)
            self.ids[key] = (tag, values)
        if tag == 'label' and values.get('for'):
            self.labels.add(values['for'])


class TestDashboardMarkup(unittest.TestCase):
    def setUp(self):
        self.page = DashboardMarkup()
        path = Path(__file__).resolve().parents[1] / 'digital-wellbeing.html'
        self.page.feed(path.read_text(encoding='utf-8'))

    def test_dialogs_start_hidden_and_have_names(self):
        self.assertFalse(self.page.duplicates)
        for key in ('app-modal', 'onboarding-modal', 'cmdk-modal'):
            _, attrs = self.page.ids[key]
            self.assertIn('hidden', attrs)
            self.assertEqual(attrs['role'], 'dialog')
            self.assertTrue(attrs.get('aria-label') or attrs.get('aria-labelledby'))
            if attrs.get('aria-labelledby'):
                self.assertIn(attrs['aria-labelledby'], self.page.ids)

    def test_setup_inputs_and_hourly_chart_have_text_alternatives(self):
        self.assertTrue({'ob-goal', 'ob-focus', 'ob-theme'} <= self.page.labels)
        _, chart = self.page.ids['hourlyChart']
        self.assertEqual(chart['role'], 'img')
        self.assertIn(chart['aria-describedby'], self.page.ids)
