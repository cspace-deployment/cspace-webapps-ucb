"""
Run in a deployed project:  python manage.py test merritt_archive
Or here, with django and lxml installed (the parts of the project that views.py needs are stand-ins):
    cd ucjeps/apps && python -m unittest merritt_archive.tests
"""

import csv
import json
import sys
import tempfile
import unittest
from os import listdir, path
from unittest import mock

import django
from django.conf import settings

if not settings.configured:
    try:
        import cspace_django_site  # noqa: F401  (a deployed project)
    except ImportError:
        settings.configure(BASE_DIR='/none', DEFAULT_CHARSET='utf-8', ALLOWED_HOSTS=['*'])
        django.setup()
        for name in ['cspace_django_site', 'cspace_django_site.main', 'common', 'common.appconfig', 'common.utils',
                     'uploadmedia', 'uploadmedia.utils', 'uploadmedia.getNumber', 'solr']:
            sys.modules[name] = mock.MagicMock()
        sys.modules['common'].cspace.getConfig.return_value.get.return_value = '5'
        sys.modules['uploadmedia.getNumber'].getNumber = lambda name, museum: (
            name, name.split('.')[0].split('_')[0], '', '')

from django.test import RequestFactory  # noqa: E402

from merritt_archive import confirmations, views  # noqa: E402

ARK = 'ark:/99999/fk4example'

# the shape of the messages Merritt sends now (CSW-976), with made-up values
XML = '''<?xml version="1.0" encoding="UTF-8"?>
<job:jobState xmlns:job='http://uc3.cdlib.org/ontology/mrt/ingest/job'>
    <job:jobStatus>COMPLETED</job:jobStatus>
    <job:submissionDate>2025-06-01T03:14:01-07:00</job:submissionDate>
    <job:objectCreator>UC/JEPS Herbaria</job:objectCreator>
    <job:objectTitle>Gayophytum "diffusum" Torr. &amp; A. Gray / José</job:objectTitle>
    <job:packageName>UC1.TIF</job:packageName>
    <job:jobID>jid-1</job:jobID>
    <job:primaryID>ark:/99999/fk4example</job:primaryID>
    <job:localID>UC1.TIF</job:localID>
</job:jobState>
'''


def as_json(**changes):
    state = {'job:jobStatus': 'COMPLETED', 'job:localID': 'UC1.TIF', 'job:primaryID': ARK, 'job:jobID': 'jid-1',
             'job:objectTitle': 'A title', 'job:completionDate': '2023-03-13T19:32:44-07:00',
             'job:packageName': 'bmu-1.checkm'}
    state.update({f'job:{key}': value for key, value in changes.items()})
    return json.dumps({'job:jobState': state}).encode()


class Parse(unittest.TestCase):

    def test_xml(self):
        job = confirmations.parse(XML.encode(), now=0)
        self.assertEqual(job, {
            'jobStatus': 'COMPLETED', 'jobID': 'jid-1', 'primaryID': ARK, 'localID': 'UC1.TIF',
            'packageName': 'UC1.TIF', 'objectTitle': 'Gayophytum "diffusum" Torr. & A. Gray / José',
            'completionDate': '1970-01-01T00:00:00Z'})

    def test_xml_with_blank_lines_or_a_bom_first(self):
        for start in [b'\n\n', b'\xef\xbb\xbf']:
            self.assertEqual(confirmations.parse(start + XML.encode())['localID'], 'UC1.TIF')

    def test_json_keeps_its_completion_date(self):
        job = confirmations.parse(as_json())
        self.assertEqual((job['localID'], job['completionDate']), ('UC1.TIF', '2023-03-13T19:32:44-07:00'))

    def test_json_title_with_quotes_and_accents(self):
        title = 'The "red" one / José'
        self.assertEqual(confirmations.parse(as_json(objectTitle=title))['objectTitle'], title)
        raw = as_json(objectTitle='X').replace(b'"X"', '"José"'.encode())
        self.assertEqual(confirmations.parse(raw)['objectTitle'], 'José')

    def test_json_with_escapes_json_does_not_allow(self):
        raw = as_json(objectTitle='X').replace(b'"X"', rb'"Jos\xe9"')
        self.assertEqual(confirmations.parse(raw)['objectTitle'], 'José')

    def test_unreadable(self):
        entity = b'<!DOCTYPE j [<!ENTITY e "UC1.TIF">]>' + XML.split('\n', 1)[1].encode()
        for body in [b'', b'hello', b'[]', b'{}', b'{"job:jobState": 1}', b'<job', b'<html/>', b'\xff\xfe\x00',
                     entity, as_json(localID=''), as_json(jobStatus=None), as_json(primaryID=''),
                     as_json(primaryID='not an ark')]:
            with self.subTest(body[:40]), self.assertRaises(confirmations.Unreadable):
                confirmations.parse(body)


class Callback(unittest.TestCase):

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.jobs = folder.name
        with open(path.join(self.jobs, 'bmu-1.queued.csv'), 'w') as f:
            f.write('UC1.TIF\t202612310301\nUC22.TIF\t202612310301\n')
        self.solr = mock.Mock()
        self.log = []
        for name, value in [('JOB_DIR', self.jobs), ('solr_connection', self.solr),
                            ('loginfo', lambda app, text, *rest: self.log.append(text))]:
            patch = mock.patch.object(views, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def post(self, body, content_type='application/json'):
        if isinstance(body, str):
            body = body.encode()
        request = RequestFactory().post('/callback//mc/jid-1', data=body, content_type=content_type)
        return views.callback(request, '/mc/jid-1').status_code

    def rows(self):
        found = {}
        for name in listdir(self.jobs):
            if name.endswith('.completed.csv'):
                with open(path.join(self.jobs, name), encoding='utf-8', newline='') as f:
                    found[name] = list(csv.reader(f, delimiter='\t'))
        return found

    def assertNothingSaved(self):
        self.solr.add_many.assert_not_called()
        self.assertEqual(self.rows(), {})

    def test_xml_labelled_json_is_recorded(self):
        self.assertEqual(self.post(XML), 200)
        (record,), = [call.args[0] for call in self.solr.add_many.call_args_list]
        date = record.pop('transaction_date_dt')
        self.assertRegex(date, r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')
        self.assertEqual(record, {'status_s': 'archived', 'accession_number_s': 'UC1',
                                  'transaction_detail_s': ARK, 'image_filename_s': 'UC1.TIF'})
        self.solr.commit.assert_called_once()
        (name, rows), = self.rows().items()
        self.assertRegex(name, r'^mrt-\d{4}-\d\d-\d\d\.completed\.csv$')
        self.assertEqual(rows, [['UC1.TIF', date, ARK, 'Gayophytum "diffusum" Torr. & A. Gray / José']])

    def test_json_is_recorded_under_its_manifest(self):
        self.assertEqual(self.post(as_json()), 200)
        self.assertEqual(self.rows(), {
            'bmu-1.completed.csv': [['UC1.TIF', '2023-03-13T19:32:44-07:00', ARK, 'A title']]})

    def test_failed_image_is_not_recorded(self):
        self.assertEqual(self.post(XML.replace('COMPLETED', 'FAILED')), 200)
        self.assertNothingSaved()
        self.assertIn('object NOT archived: FAILED / jid-1 / UC1.TIF', self.log)

    def test_image_we_did_not_queue_is_not_recorded(self):
        for image in ['UC2.TIF', 'UC1', 'uc1.tif']:
            self.assertEqual(self.post(XML.replace('UC1.TIF', image)), 400)
        self.assertNothingSaved()

    def test_unreadable_message_is_an_error_and_is_logged(self):
        self.assertEqual(self.post('hello'), 400)
        self.assertNothingSaved()
        self.assertTrue(any("could not be processed" in line and 'hello' in line for line in self.log))

    def test_package_name_cannot_choose_another_folder(self):
        self.assertEqual(self.post(as_json(packageName='../x.checkm')), 200)
        (name,) = self.rows()
        self.assertTrue(name.startswith('mrt-'))

    def test_solr_failure_still_writes_the_file_but_is_an_error(self):
        self.solr.add_many.side_effect = Exception('down')
        self.assertEqual(self.post(as_json()), 500)
        self.assertEqual(len(self.rows()['bmu-1.completed.csv']), 1)

    def test_file_failure_still_writes_solr_but_is_an_error(self):
        with mock.patch.object(views.csv, 'writer', side_effect=OSError('full')):
            self.assertEqual(self.post(as_json()), 500)
        self.solr.commit.assert_called_once()

    def test_get_saves_nothing(self):
        self.assertEqual(views.callback(RequestFactory().get('/callback/x'), 'x').status_code, 200)
        self.assertNothingSaved()


if __name__ == '__main__':
    unittest.main()
