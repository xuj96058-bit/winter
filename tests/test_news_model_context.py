from concurrent.futures import ThreadPoolExecutor
from unittest import TestCase

from winter_agents import model_tools, news_model_context as context


class NewsContextTests(TestCase):
    def test_nested_task_and_exception_restore_prior_provider(self):
        first, second = object(), object()
        self.assertIs(context.current(), model_tools)
        with context.using(first):
            self.assertIs(context.current(), first)
            for reset in (None, model_tools):
                with context.using(reset):
                    self.assertIs(context.current(), model_tools)
                    self.assertIsNone(context.provider())
                self.assertIs(context.current(), first)
            with self.assertRaises(RuntimeError), context.using(second):
                self.assertIs(context.current(), second)
                raise RuntimeError("interrupted research")
            self.assertIs(context.current(), first)
        self.assertIsNone(context.provider())

    def test_independent_worker_has_no_ambient_cloud_authorization(self):
        with ThreadPoolExecutor(max_workers=1) as worker:
            self.assertIsNone(worker.submit(context.provider).result())
            with context.using(object()):
                self.assertIs(worker.submit(context.current).result(), model_tools)
