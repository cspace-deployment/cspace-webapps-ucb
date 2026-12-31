"""
Read the message Merritt sends when it finishes with an image (its 'callback').

Merritt can send it as XML or JSON, and the Content-Type header doesn't reliably say which, so we look
at the message itself. This module has no Django or Solr in it: views.callback does the saving.
"""

import json
import re
import time
from os import listdir, path

from lxml import etree

ARCHIVED = 'COMPLETED'

FIELDS = ['jobStatus', 'jobID', 'primaryID', 'localID', 'packageName', 'objectTitle', 'completionDate']


class Unreadable(Exception):
    """The message isn't a Merritt job state we can read."""


def parse(body, now=None):
    """
    Return the fields of a job state as a dict of strings; a field Merritt didn't send is ''.

    body is the request's body, in bytes. Merritt's XML has no completionDate, so when there is none we use
    the time the message arrived (UTC, in the format Solr expects).
    """
    if body.lstrip(b'\xef\xbb\xbf \t\r\n').startswith(b'<'):
        state = _from_xml(body.strip())
    else:
        state = _from_json(body)

    # one line per value: these go into tab-delimited files and the log
    job = {field: ' '.join(str(state.get(field) or '').split()) for field in FIELDS}
    for field in ['jobStatus', 'localID']:
        if not job[field]:
            raise Unreadable(f'no {field}')
    if job['jobStatus'] == ARCHIVED and not re.fullmatch(r'ark:/\w+/\w+', job['primaryID'], re.ASCII):
        raise Unreadable('no usable primaryID')
    if not job['completionDate']:
        job['completionDate'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now))
    return job


def _from_xml(body):
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    try:
        root = etree.fromstring(body, parser)
    except (etree.XMLSyntaxError, ValueError) as e:
        raise Unreadable(f'bad XML: {e}')
    if root.getroottree().docinfo.doctype:
        raise Unreadable('XML with a DOCTYPE')
    if etree.QName(root).localname != 'jobState':
        raise Unreadable('XML, but not a jobState')
    return {etree.QName(child).localname: child.text for child in root.iterchildren(tag=etree.Element)}


def _from_json(body):
    try:
        message = json.loads(body)
    except ValueError:
        # some of Merritt's messages in 2023 had escapes that aren't valid JSON
        try:
            message = json.loads(body.decode('unicode-escape'))
        except ValueError as e:
            raise Unreadable(f'neither XML nor JSON: {e}')
    state = message.get('job:jobState') if isinstance(message, dict) else None
    if not isinstance(state, dict):
        raise Unreadable('JSON, but no job:jobState')
    return {key.split(':')[-1]: value for key, value in state.items()}


def was_queued(image, job_dir):
    """
    Is this one of the images we queued for Merritt? step4_send_to_merritt.sh lists them in *.queued.csv.

    Newest BMU jobs first ('bmu-<date>' sorts after 'arc-'), as the answer is nearly always in one of those.
    """
    wanted = image.encode('utf-8')
    for name in sorted((f for f in listdir(job_dir) if f.endswith('.queued.csv')), reverse=True):
        with open(path.join(job_dir, name), 'rb') as queued:
            if any(line.rstrip(b'\r\n').split(b'\t')[0] == wanted for line in queued):
                return True
    return False


def completed_job_name(package_name, now=None):
    """
    The job whose .completed.csv file lists this image: the manifest's name when Merritt gives it,
    otherwise one file per day.
    """
    match = re.fullmatch(r'([\w-]+)\.checkm', package_name, re.ASCII)
    if match:
        return match.group(1)
    return 'mrt-' + time.strftime('%Y-%m-%d', time.localtime(now))
