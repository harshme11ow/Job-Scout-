import json
import tempfile
import unittest
from pathlib import Path

from deploy.pi.check import release_ai_config


class PiDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = self.root / 'ai.json'
        self.openai = {
            'enabled': False, 'minimum_score': 65, 'monthly_budget_usd': 3,
            'primary': {'model': 'gpt-5.4-nano', 'daily_limit': 7,
                        'input_usd_per_million': 0.20, 'output_usd_per_million': 1.25},
            'advanced': {'model': 'gpt-5.4-mini', 'enabled': True, 'daily_limit': 2,
                         'input_usd_per_million': 0.75, 'output_usd_per_million': 4.50},
        }
        self.gemini = json.loads(
            (Path(__file__).resolve().parents[1] / 'config' / 'ai.json').read_text(encoding='utf-8')
        )
        self.openai_template = self.root / 'openai.json'
        self.gemini_template = self.root / 'gemini.json'
        self.openai_template.write_text(json.dumps(self.openai), encoding='utf-8')
        self.gemini_template.write_text(json.dumps(self.gemini), encoding='utf-8')

    def test_upgrade_and_rollback_switch_models_without_resetting_user_ai_settings(self):
        self.settings.write_text(json.dumps(self.openai), encoding='utf-8')
        upgraded = json.loads(release_ai_config(self.settings, self.gemini_template))
        self.assertFalse(upgraded['enabled'])
        self.assertEqual(upgraded['minimum_score'], 65)
        self.assertEqual(upgraded['monthly_budget_usd'], 3)
        for stage in ('primary', 'advanced'):
            for field in ('model', 'input_usd_per_million', 'output_usd_per_million'):
                self.assertEqual(upgraded[stage][field], self.gemini[stage][field])
            self.assertEqual(upgraded[stage]['daily_limit'], self.openai[stage]['daily_limit'])
        self.assertTrue(upgraded['advanced']['enabled'])

        upgraded['monthly_budget_usd'] = 4
        self.settings.write_text(json.dumps(upgraded), encoding='utf-8')
        rolled_back = json.loads(release_ai_config(self.settings, self.openai_template))
        self.assertEqual(rolled_back['primary']['model'], self.openai['primary']['model'])
        self.assertEqual(rolled_back['primary']['output_usd_per_million'], 1.25)
        self.assertEqual(rolled_back['monthly_budget_usd'], 4)
        self.assertEqual(rolled_back['primary']['daily_limit'], 7)

    def test_same_provider_keeps_existing_model_and_explicit_ai_preferences(self):
        custom = {**self.gemini, 'enabled': False, 'primary': {
            **self.gemini['primary'], 'model': 'gemini-custom', 'input_usd_per_million': 0.42,
        }}
        original = json.dumps(custom, indent=4) + '\n'
        self.settings.write_text(original, encoding='utf-8')
        self.assertEqual(release_ai_config(self.settings, self.gemini_template), original)
