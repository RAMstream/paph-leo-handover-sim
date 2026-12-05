"""Run the installed PAPH CLI; observe only publication and validation-trial boundaries."""
import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sys
from tempfile import mkdtemp


_TRIAL_DIR = '_PAPH_OBSERVE_TRIAL_DIR'


def utc():
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def observe_trials(folder):
    from paph.benchmark import calibrate

    shuffled = calibrate.shuffled
    journal = Path(folder) / f'{os.getpid()}.jsonl'

    def observed(items, *identity):
        sequence = shuffled(items, *identity)
        if identity[:1] != ('validation',):
            return sequence
        _, scenario, seed = identity

        def trials():
            # _validate advances this iterator only after checking and recording the
            # preceding result. An exception or killed worker leaves no 'done' event.
            with journal.open('a', encoding='utf-8', buffering=1) as stream:
                for policy, params in sequence:
                    key = [scenario, seed, policy, params]
                    print(json.dumps([utc(), 'start', key]), file=stream)
                    yield policy, params
                    print(json.dumps([utc(), 'done', key]), file=stream)
        return trials()

    calibrate.shuffled = observed


def observe_command(module, name, run, stage):
    command = getattr(module, name)
    publication = module.publication

    def observed(profile, output, **kwargs):
        @contextmanager
        def published(destination):
            with publication(destination) as working:
                info = dict(stage=stage, command=name, profile=profile, started_at=utc(), pid=os.getpid(),
                            output=str(destination.resolve()), working=str(working))
                if name == 'calibrate' and profile == 'research':
                    plan = module.study_design()['calibration'][profile]
                    info['validation_total'] = (len(plan['scenarios']) * len(plan['validation']['seeds']) *
                                                len(module.parameter_trials(plan['grid'])))
                    # A new attempt must not inherit successes from a failed attempt.
                    folder = mkdtemp(prefix='trials-', dir=run)
                    info['trials'] = Path(folder).name
                    os.environ[_TRIAL_DIR] = folder
                    observe_trials(folder)
                temporary = run / f'.observer-{os.getpid()}.tmp'
                temporary.write_text(json.dumps(info) + '\n', encoding='utf-8')
                temporary.replace(run / 'observer.json')
                yield working
        module.publication = published
        try:
            return command(profile, output, **kwargs)
        finally:
            module.publication = publication

    setattr(module, name, observed)


def main():
    from paph.cli import main as cli

    run = os.getenv('PAPH_RUN_DIR')
    stage = os.getenv('PAPH_STAGE')
    if run and stage and sys.argv[1:2] in (['calibrate'], ['benchmark']):
        if sys.argv[1] == 'calibrate':
            from paph.benchmark import calibrate as module
        else:
            from paph.benchmark import runner as module
        observe_command(module, sys.argv[1], Path(run), stage)
    return cli()


if __name__ == '__mp_main__' and os.environ.get(_TRIAL_DIR):
    # multiprocessing.spawn re-executes the entry script before unpickling the
    # production worker. Do not touch benchmark workers (including scaling RSS).
    observe_trials(os.environ[_TRIAL_DIR])
elif __name__ == '__main__':
    raise SystemExit(main())
