"""
Run here, with lxml installed:  cd ucjeps/apps/merritt_archive && python -m unittest test_recover_confirmations
"""

import contextlib
import importlib.util
import io
import os
import tempfile
import unittest
from os import path
from unittest import mock

_spec = importlib.util.spec_from_file_location('recover_confirmations', path.join(
    path.dirname(path.abspath(__file__)), 'code', 'batch', 'recover_confirmations.py'))
recover = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(recover)

XML = '''<?xml version="1.0" encoding="UTF-8"?>
<job:jobState xmlns:job='http://uc3.cdlib.org/ontology/mrt/ingest/job'>
    <job:jobStatus>{status}</job:jobStatus>
    <job:objectTitle>Pteris "x" L. / José</job:objectTitle>
    <job:packageName>{image}</job:packageName>
    <job:primaryID>{ark}</job:primaryID>
    <job:localID>{image}</job:localID>
</job:jobState>
'''


def line(image, ark='ark:/99999/one', when='2026-11-10 03:00:00', status='COMPLETED'):
    body = XML.format(image=image, ark=ark, status=status).encode()
    return (f'{when},123 INFO common.utils merritt_archive :: callback could not be processed {body} :: - :: - :: \n')


class FakeSolr:
    def __init__(self, core=None):
        self.docs = {}

    def archived(self, images):
        found = {}
        for doc in self.docs.values():
            if doc['image_filename_s'] in images:
                found.setdefault(doc['image_filename_s'], set()).add(doc['transaction_detail_s'])
        return found

    def added(self):
        return sum(key.startswith(recover.ID_PREFIX) for key in self.docs)

    def update(self, command):
        if isinstance(command, dict):
            assert command == {'delete': {'query': 'id:csw-1095-*'}}
            self.docs = {k: v for k, v in self.docs.items() if not k.startswith(recover.ID_PREFIX)}
        else:
            self.docs.update({doc['id']: doc for doc in command})


class Recover(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.logs, self.jobs = path.join(folder.name, 'logs'), path.join(folder.name, 'jobs')
        os.mkdir(self.logs)
        os.mkdir(self.jobs)
        self.write(self.jobs, 'bmu-1.queued.csv', 'UC1.TIF\t2026\nUC1_2.TIF\t2026\nUC2.TIF\t2026\n')
        self.solr = FakeSolr()
        self.completed = path.join(self.jobs, recover.COMPLETED_FILE)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(recover, 'Solr', lambda core: self.solr).start()
        mock.patch.dict(os.environ).start()

    def write(self, folder, name, text):
        with open(path.join(folder, name), 'w', encoding='utf-8') as f:
            f.write(text)

    def run_it(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ok = recover.main(['--jobs', self.jobs] + list(args or ['--logs', self.logs, '--apply']))
        return ok, out.getvalue()

    def rows(self):
        with open(self.completed, encoding='utf-8') as f:
            return f.read().splitlines()

    def test_records_each_image_once_with_its_first_time(self):
        self.write(self.logs, 'ucjeps.webapps.log', line('UC1.TIF', when='2026-11-11 03:00:00'))
        self.write(self.logs, 'ucjeps.webapps.log.1', line('UC1.TIF') + line('UC1_2.TIF', 'ark:/99999/two'))
        ok, out = self.run_it()
        self.assertTrue(ok, out)
        self.assertEqual(self.solr.docs['csw-1095-UC1.TIF'], {
            'id': 'csw-1095-UC1.TIF', 'status_s': 'archived', 'accession_number_s': 'UC1',
            'transaction_date_dt': '2026-11-10T11:00:00Z', 'transaction_detail_s': 'ark:/99999/one',
            'image_filename_s': 'UC1.TIF'})
        self.assertEqual(self.solr.docs['csw-1095-UC1_2.TIF']['accession_number_s'], 'UC1')
        self.assertEqual(len(self.solr.docs), 2)
        self.assertEqual(self.rows()[0], 'UC1.TIF\t2026-11-10T11:00:00Z\tark:/99999/one\t"Pteris ""x"" L. / José"')
        self.assertEqual(len(self.rows()), 2)

    def test_summer_time(self):
        self.write(self.logs, 'ucjeps.webapps.log', line('UC1.TIF', when='2026-10-29 03:00:00'))
        self.run_it()
        self.assertEqual(self.solr.docs['csw-1095-UC1.TIF']['transaction_date_dt'], '2026-10-29T10:00:00Z')

    def test_changes_nothing_without_apply(self):
        self.write(self.logs, 'ucjeps.webapps.log', line('UC1.TIF'))
        ok, out = self.run_it('--logs', self.logs)
        self.assertIn('Solr: 1 to add', out)
        self.assertEqual((self.solr.docs, os.listdir(self.jobs)), ({}, ['bmu-1.queued.csv']))

    def test_running_again_changes_nothing(self):
        self.write(self.logs, 'ucjeps.webapps.log', line('UC1.TIF'))
        self.run_it()
        docs, rows = dict(self.solr.docs), self.rows()
        ok, out = self.run_it()
        self.assertTrue(ok)
        self.assertIn('Solr: 0 to add, 1 already there', out)
        self.assertEqual((self.solr.docs, self.rows()), (docs, rows))

    def test_skips_what_the_website_recorded(self):
        self.solr.docs['uuid'] = {'image_filename_s': 'UC1.TIF', 'transaction_detail_s': 'ark:/99999/one'}
        self.write(self.jobs, 'mrt-2027-01-02.completed.csv', 'UC1.TIF\t2027\tark:/99999/one\t\n')
        self.write(self.logs, 'ucjeps.webapps.log', line('UC1.TIF') + line('UC2.TIF', 'ark:/99999/two'))
        self.run_it()
        self.assertEqual(set(self.solr.docs), {'uuid', 'csw-1095-UC2.TIF'})
        self.assertEqual(len(self.rows()), 1)

    def test_leaves_out_and_reports_what_it_cannot_trust(self):
        self.write(self.logs, 'ucjeps.webapps.log', ''.join([
            line('UC1.TIF', status='FAILED'), line('UC9.TIF'), line('UC2.TIF'), line('UC2.TIF', 'ark:/99999/two'),
            "2026-11-10 03:00:00,1 INFO x callback could not be processed b'junk' ::\n"]))
        ok, out = self.run_it()
        self.assertEqual(self.solr.docs, {})
        self.assertFalse(path.exists(self.completed))
        for text in ['FAILED', 'UC9.TIF: not in any queued file', 'UC2.TIF: two arks', 'log line 5', 'problems: 4']:
            self.assertIn(text, out)

    def test_finishes_a_run_that_stopped_halfway(self):
        self.write(self.logs, 'ucjeps.webapps.log', line('UC1.TIF'))
        with mock.patch.object(self.solr, 'update', side_effect=OSError('down')), self.assertRaises(OSError):
            self.run_it()
        self.assertTrue(self.run_it()[0])
        self.assertEqual((len(self.solr.docs), len(self.rows())), (1, 1))

    def test_undo(self):
        self.solr.docs['uuid'] = {'image_filename_s': 'UC2.TIF', 'transaction_detail_s': 'ark:/99999/two'}
        self.write(self.logs, 'ucjeps.webapps.log', line('UC1.TIF'))
        self.run_it()
        self.run_it('--undo')
        self.assertEqual(len(self.solr.docs), 2)
        self.assertTrue(self.run_it('--undo', '--apply')[0])
        self.assertEqual((set(self.solr.docs), path.exists(self.completed)), ({'uuid'}, False))


if __name__ == '__main__':
    unittest.main()
