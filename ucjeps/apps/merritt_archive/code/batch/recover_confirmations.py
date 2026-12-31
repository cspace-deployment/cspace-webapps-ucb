#!/usr/bin/env python3
"""
Record the Merritt confirmations that the website received but couldn't read (CSW-1095).

They are only in the website's logs. This reads saved copies of those logs, and adds each image to the Solr core and
to one file of completed images, as views.callback does for new confirmations.

    recover_confirmations.py --logs FOLDER            say what it would do; changes nothing
    recover_confirmations.py --logs FOLDER --apply    do it
    recover_confirmations.py --undo [--apply]         take out what it added

It's safe to run again: images already recorded are skipped, and a record it adds twice replaces itself.
Needs lxml, so on the server use the webapps' Python: /home/app_cspace/venv/bin/python
"""

import argparse
import ast
import csv
import glob
import importlib.util
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

# the website's own code for reading a confirmation
_spec = importlib.util.spec_from_file_location('merritt_confirmations', os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'confirmations.py'))
confirmations = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(confirmations)

ID_PREFIX = 'csw-1095-'
# not mrt-*: run_tidy.sh picks the files to clean up by that name
COMPLETED_FILE = 'csw-1095-recovered.completed.csv'
BATCH = 500

# a log line from before the fix: the time (Pacific), then the message as Python prints bytes
LINE = re.compile(r'''^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d).*?callback could not be processed '''
                  r'''(b'(?:[^'\\]|\\.)*'|b"(?:[^"\\]|\\.)*")''')


class Solr:
    def __init__(self, core):
        self.core = core.rstrip('/')

    def _call(self, handler, data, content_type):
        request = urllib.request.Request(f'{self.core}/{handler}', data=data, headers={'Content-Type': content_type})
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.load(response)

    def select(self, **params):
        data = urllib.parse.urlencode(dict(params, wt='json')).encode()
        return self._call('select', data, 'application/x-www-form-urlencoded')['response']

    def update(self, command):
        self._call('update?commit=true&wt=json', json.dumps(command).encode(), 'application/json')

    def archived(self, images):
        """{image: set of arks} for those of these images that are recorded as archived."""
        found = {}
        images = sorted(images)
        for i in range(0, len(images), BATCH):
            names = ' OR '.join(json.dumps(image) for image in images[i:i + BATCH])
            answer = self.select(q=f'image_filename_s:({names})', fq='status_s:archived', rows=100000,
                                 fl='image_filename_s,transaction_detail_s')
            for doc in answer['docs']:
                found.setdefault(doc['image_filename_s'], set()).add(doc.get('transaction_detail_s'))
        return found

    def added(self):
        return self.select(q=f'id:{ID_PREFIX}*', rows=0)['numFound']


def read_logs(folder):
    """
    Return ({image: confirmation}, problems, number of messages) from the logs in the folder.

    An image that was confirmed more than once keeps its first confirmation.
    """
    found, problems, count = {}, [], 0
    files = sorted(glob.glob(os.path.join(folder, '*.webapps.log*')))
    if not files:
        raise SystemExit(f'no *.webapps.log* files in {folder}')
    for name in files:
        with open(name, encoding='utf-8', errors='replace') as log:
            for number, line in enumerate(log, 1):
                match = LINE.match(line)
                if not match:
                    continue
                count += 1
                arrived = time.mktime(time.strptime(match.group(1), '%Y-%m-%d %H:%M:%S'))
                try:
                    job = confirmations.parse(ast.literal_eval(match.group(2)), arrived)
                except (confirmations.Unreadable, SyntaxError, ValueError) as e:
                    problems.append(f'{os.path.basename(name)} line {number}: {e}')
                    continue
                if job['jobStatus'] != confirmations.ARCHIVED:
                    problems.append(f"{job['localID']}: {job['jobStatus']}, not archived")
                    continue
                job['arrived'] = arrived
                other = found.get(job['localID'])
                if other and other['primaryID'] != job['primaryID']:
                    problems.append(f"{job['localID']}: two arks, {other['primaryID']} and {job['primaryID']}")
                if not other or arrived < other['arrived']:
                    found[job['localID']] = job
    # we can't tell which ark is right, so leave those images out
    for problem in problems:
        if ': two arks, ' in problem:
            found.pop(problem.split(': two arks, ')[0], None)
    return found, problems, count


def first_column(pattern, skip=None):
    names = set()
    for name in glob.glob(pattern):
        if os.path.basename(name) != skip:
            with open(name, encoding='utf-8', errors='replace') as lines:
                names.update(line.rstrip('\r\n').split('\t')[0] for line in lines)
    return names


def solr_document(job):
    image = job['localID']
    return {'id': ID_PREFIX + image,
            'status_s': 'archived',
            # as uploadmedia.getNumber does for ucjeps
            'accession_number_s': image.split('.')[0].split('_')[0],
            'transaction_date_dt': job['completionDate'],
            'transaction_detail_s': job['primaryID'],
            'image_filename_s': image}


def write_completed(name, jobs):
    """Write the whole file, then put it in place, so that nobody sees half of it."""
    with open(name + '.inprogress', 'w', encoding='utf-8', newline='') as f:
        writer = csv.writer(f, delimiter='\t')
        for job in jobs:
            writer.writerow([job['localID'], job['completionDate'], job['primaryID'], job['objectTitle']])
    os.replace(name + '.inprogress', name)


def recover(solr, logs, jobs_folder, apply):
    found, problems, count = read_logs(logs)
    print(f'{count} confirmations in the logs, for {len(found)} images we can record')

    queued = first_column(os.path.join(jobs_folder, '*.queued.csv'))
    for image in sorted(set(found) - queued):
        problems.append(f'{image}: not in any queued file')
        del found[image]

    in_solr = solr.archived(found)
    for image, arks in sorted(in_solr.items()):
        if found[image]['primaryID'] not in arks:
            problems.append(f"{image}: Solr has {', '.join(map(str, arks))}, the logs have {found[image]['primaryID']}")
    to_solr = [found[image] for image in sorted(set(found) - set(in_solr))]
    listed = first_column(os.path.join(jobs_folder, '*.completed.csv'), skip=COMPLETED_FILE)
    to_file = [found[image] for image in sorted(set(found) - listed)]

    print(f'Solr: {len(to_solr)} to add, {len(in_solr)} already there')
    print(f'{COMPLETED_FILE}: {len(to_file)} to list, {len(found) - len(to_file)} already in another file')
    print(f'problems: {len(problems)}')
    for problem in problems[:20]:
        print(f'  {problem}')
    if not apply:
        print('Nothing was changed. Add --apply to record them.')
        return True

    if to_file:
        write_completed(os.path.join(jobs_folder, COMPLETED_FILE), to_file)
    for i in range(0, len(to_solr), BATCH):
        solr.update([solr_document(job) for job in to_solr[i:i + BATCH]])

    now = solr.archived(found)
    missing = [image for image in found if image not in now]
    unlisted = set(found) - first_column(os.path.join(jobs_folder, '*.completed.csv'))
    print(f'Checked: {len(now)} of {len(found)} are in Solr, {len(found) - len(unlisted)} are in a completed file')
    return not missing and not unlisted


def undo(solr, jobs_folder, apply):
    name = os.path.join(jobs_folder, COMPLETED_FILE)
    exists = os.path.exists(name)
    print(f"To take out: {solr.added()} Solr records, {'and ' + name if exists else 'and no file'}")
    if not apply:
        print('Nothing was changed. Add --apply to take them out.')
        return True
    solr.update({'delete': {'query': f'id:{ID_PREFIX}*'}})
    if exists:
        os.remove(name)
    left = solr.added()
    print(f'{left} Solr records left. The hourly sync may have copied the file to S3; that copy is still there.')
    return left == 0


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--logs', help='the folder with the saved logs')
    parser.add_argument('--jobs', default='/cspace/merritt/jobs', help='the job files (%(default)s)')
    parser.add_argument('--solr', default='http://localhost:8983/solr/ucjeps-merritt', help='the core (%(default)s)')
    parser.add_argument('--apply', action='store_true', help='make the changes')
    parser.add_argument('--undo', action='store_true', help='take out what this script added')
    options = parser.parse_args(args)
    if bool(options.logs) == options.undo:
        parser.error('give either --logs or --undo')
    if not os.path.isdir(options.jobs):
        parser.error(f'no such folder: {options.jobs}')

    # the logs are in the server's time
    os.environ['TZ'] = 'America/Los_Angeles'
    time.tzset()

    solr = Solr(options.solr)
    if options.undo:
        return undo(solr, options.jobs, options.apply)
    return recover(solr, options.logs, options.jobs, options.apply)


if __name__ == '__main__':
    sys.exit(0 if main() else 1)
