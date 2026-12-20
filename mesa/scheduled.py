"""What the Windows scheduler runs every 6 hours: bring in changes made on the online dashboard, read the boards, publish online.

  python -m mesa.scheduled            (add --no-cloud to skip the online copy)
"""
import sys, traceback

from . import cloud, pipeline, schema


def main():
    use_cloud = "--no-cloud" not in sys.argv and cloud.configured()
    if use_cloud:
        try:
            cloud.pull(schema.DATA)            # Keep/Drop, batches sent or edited online, the sent ledger
        except Exception as e:
            print(f"cloud pull failed, continuing with the local copy: {e}")
    ok = True
    try:
        pipeline.run()
    except Exception:
        traceback.print_exc(); ok = False
    if use_cloud:
        try:
            cloud.push(schema.DATA)
        except Exception as e:
            print(f"cloud push failed: {e}"); ok = False
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
