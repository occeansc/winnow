import copy
import json
import unittest
from winnow.render import public_dossier, method_body

class PublicReviewPrivacyTests(unittest.TestCase):
    def test_producer_receipts_stay_private(self):
        dossier = {'metadata': {'research_producer': {'name': 'Private Producer', 'receipts': [{'session_id': 'private-session', 'raw_sha256': 'private-hash'}]}, 'evidence_manifest': '/private/path'}, 'lane1': [{'retained_evidence': {'file': '/private/evidence'}}], 'lane2': []}
        original = copy.deepcopy(dossier)
        public = public_dossier(dossier)
        for token in ['session_id', 'raw_sha256', 'private-session', 'retained_evidence', '/private/']:
            self.assertNotIn(token, json.dumps(public))
        self.assertEqual(public['metadata']['research_producer'], {'name': 'Winnow', 'kind': 'Research'})
        self.assertNotIn('Private Producer', json.dumps(public))
        self.assertEqual(dossier, original)

    def test_lane_copy_does_not_claim_grade_b_has_consensus(self):
        from unittest.mock import Mock
        from winnow.render import lane_html
        text = lane_html(Mock(lane1=[], lane2=[]), "lane1")
        self.assertIn("Company-specific hypotheses", text)
        self.assertNotIn("filing plus an independent expectation source", text)
        self.assertIn("Grade B research lacks an independent market-expectations source", method_body())

    def test_method_describes_actual_ai_review_policy(self):
        text = method_body()
        self.assertIn('independent review', text)
        self.assertIn('not human attestation', text)
        self.assertIn('Grade B', text)
        self.assertIn('previous visible edition stays intact', text)
