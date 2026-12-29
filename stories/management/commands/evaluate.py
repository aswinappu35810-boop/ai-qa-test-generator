from django.core.management.base import BaseCommand, CommandError

from stories.evaluation import evaluate_generated, evaluate_story, summarize
from stories.llm import GenerationError
from stories.models import Story
from stories.sandbox import SandboxError


class Command(BaseCommand):
    help = "Measure how many planted bugs the generated tests catch. Needs no worker and no running sample API."

    def add_arguments(self, parser):
        parser.add_argument("--suites", type=int, default=1, help="how many fresh suites to generate (default 1)")
        parser.add_argument("--story", type=int, help="score this story's approved tests instead of generating")
        parser.add_argument("--repair", action="store_true", help="also break a script in six ways and repair it")

    def handle(self, *args, suites, story, repair, **options):
        if suites < 1:
            raise CommandError("--suites must be at least 1.")

        def log(text):
            self.stdout.write(text)
            self.stdout.flush()

        try:
            if story:
                evaluation = evaluate_story(Story.objects.get(pk=story), repair, log)
            else:
                evaluation = evaluate_generated(suites, repair, log)
        except Story.DoesNotExist:
            raise CommandError(f"There is no story {story}.")
        except (GenerationError, SandboxError, ValueError) as e:
            raise CommandError(str(e))

        s = summarize(evaluation)
        log(f"\nBugs caught:   {s['caught']} of {s['chances']} ({s['caught_rate']}%)")
        log(f"False alarms:  {len(s['false_alarms'])} of {s['tests']} tests ({s['false_alarm_rate']}%)")
        log(f"Runnable:      {s['runnable_before']}% before repair, {s['runnable_after']}% after")
        if s["repair"]:
            log(f"Broken on purpose: {s['repair_before']}% runnable before repair, {s['repair_after']}% after")
        log(f"Saved. Open /evaluations/{evaluation.pk}/ on the website.")
