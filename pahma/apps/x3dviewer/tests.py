"""
Tests for the 3D viewer's page. Run them in a deployed PAHMA project: python manage.py test x3dviewer
The script that loads the model has its own: see js_tests/viewer.test.mjs.
"""

from unittest import mock

from django.contrib.auth.models import User
from django.contrib.staticfiles import finders
from django.test import RequestFactory, SimpleTestCase

from x3dviewer import views


class ViewerPage(SimpleTestCase):

    def page(self, csid='0a1b2c3d-1111'):
        request = RequestFactory().get('/x3dviewer/', {'csid': csid, 'name': 'cube.x3d'})
        request.user = User(username='staff')
        with mock.patch.object(views, 'X3D_SERVER', '/pahma/staffimages'):
            return views.x3dviewer(request).content.decode()

    def test_nothing_comes_from_another_site(self):
        page = self.page()
        self.assertNotIn('x3dom.org', page)
        for name in 'x3dom.js', 'x3dom.css', 'viewer.js':
            self.assertIn('x3dviewer/' + name, page)
            self.assertIsNotNone(finders.find('x3dviewer/' + name))

    def test_the_model_is_left_to_the_script(self):
        self.assertIn('<inline data-model="/pahma/staffimages/blobs/0a1b2c3d-1111/content" '
                      'data-files="/pahma/staffimages"></inline>', self.page())

    def test_the_address_is_escaped(self):
        self.assertNotIn('"><script>alert', self.page('"><script>alert(1)</script>'))
