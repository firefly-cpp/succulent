import glob
import os
import unittest

import yaml

from succulent.processing import Processing


def check(config, format='csv'):
    return Processing(config=config, format=format, unittest=True)


class TestConfigurationValidation(unittest.TestCase):

    def assertInvalid(self, config, message, format='csv'):
        with self.assertRaises(ValueError) as error:
            check(config, format)
        self.assertTrue(str(error.exception).startswith('Invalid configuration:'), str(error.exception))
        self.assertIn(message, str(error.exception))

    def test_empty_or_not_a_mapping(self):
        self.assertInvalid(None, 'the configuration file is empty')
        self.assertInvalid([], 'must be a set of settings')
        self.assertInvalid('data', 'must be a set of settings')

    def test_data(self):
        self.assertInvalid({}, '"data" is missing')
        self.assertInvalid({'data': 'temperature'}, '"data" must be a list')
        self.assertInvalid({'data': []}, '"data" must be a list with at least one entry')
        self.assertInvalid({'data': ['temperature']}, 'entry 1 in "data" must be a set of settings')

    def test_names(self):
        self.assertInvalid({'data': [{'name': 'a'}, {'min': 1}]}, 'entry 2 in "data" needs a "name"')
        self.assertInvalid({'data': [{'name': 2024}]}, "put it in quotes, e.g. name: '2024'")
        self.assertInvalid({'data': [{'name': ' '}]}, 'must be text')
        self.assertInvalid({'data': [{'name': 'a'}, {'name': 'a'}]}, '"a" is used more than once')

    def test_bounds(self):
        self.assertInvalid({'data': [{'name': 'a', 'min': 'low'}]}, '"min" of "a" must be a number')
        self.assertInvalid({'data': [{'name': 'a', 'max': True}]}, '"max" of "a" must be a number')
        self.assertInvalid({'data': [{'name': 'a', 'min': 10, 'max': 5}]}, 'is larger than its "max"')

    def test_results(self):
        self.assertInvalid({'data': [{'name': 'a'}], 'results': 'yes'}, '"results" must be a list')

    def test_image(self):
        self.assertInvalid({}, 'data: [{key: image}]', format='image')
        self.assertInvalid({'data': [{'name': 'x'}]}, 'needs a "key"', format='image')
        self.assertInvalid({'data': [{'key': ''}]}, 'needs a "key"', format='image')

    def test_invalid_format(self):
        with self.assertRaises(ValueError) as error:
            check({'data': [{'name': 'a'}]}, format='yaml')
        self.assertIn('use csv, json, sqlite, xml or image', str(error.exception))

    def test_valid_configurations_are_accepted(self):
        processing = check({'data': [{'name': 'a', 'min': '10', 'max': 20.5},
                                     {'name': 'b', 'min': None, 'max': None},
                                     {'name': 'c', 'min': 5, 'max': 5}]})
        self.assertEqual(processing.columns, ['a', 'b', 'c'])
        self.assertEqual(processing.boundaries, [{'a': {'min': '10', 'max': 20.5}}, {'c': {'min': 5, 'max': 5}}])

    def test_results_as_mapping(self):
        processing = check({'data': [{'name': 'a'}], 'results': {'enable': True, 'export': True}})
        self.assertTrue(processing.enable_results)
        self.assertTrue(processing.enable_export)

    def test_example_and_test_configurations(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        paths = glob.glob(os.path.join(root, 'examples', '**', '*.yml'), recursive=True)
        paths += glob.glob(os.path.join(root, 'tests', '*.yml'))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(path=os.path.relpath(path, root)):
                with open(path) as f:
                    config = yaml.safe_load(f)
                check(config, 'image' if 'key' in config['data'][0] else 'csv')


if __name__ == '__main__':
    unittest.main()
