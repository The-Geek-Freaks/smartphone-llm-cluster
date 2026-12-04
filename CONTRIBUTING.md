# Contributing

The most useful thing you can send is a measurement from phones we do not
have. Use the [phone report](../../issues/new?template=phone-report.yml):
phone, chip, Android version, what you ran and what came out.

## Changes to the code

- The controller is Python 3.11 with the standard library only. Please keep
  it that way: it has to run on whatever small machine someone has.
- Run the tests of the part you touched before you open a pull request.

      (cd dashboard/backend && python3 -B -m unittest discover -p 'test_*.py')
      (cd fleet && python3 -B -m unittest test_fleet)
      (cd reconnect && python3 -B -m unittest test_reconnect)
      (cd control && python3 -B -m unittest test_phonectl)
      (cd cluster && python3 -B -m unittest test_controller)     # needs the test model, see models/README.md

- `dashboard/static/index.html` is generated. Change
  `dashboard/build_page.py` and run it; the design in
  `dashboard/design-v3-source/` stays as delivered.
- `dashboard/backend/architecture-contract.json` lists the backend's
  modules and which of them may import which. A new module goes in there.
- A claim about speed needs a log. Put the raw output under
  `benchmark/results/` and name it in the text.

## Changes to the phone app

Our changes to DistAI live in `distai/distai-cluster.patch`. If your change
is useful to everyone who runs DistAI, send it upstream first.

## Security

There is no authentication in this project, by design of what it builds
on. If you find a way in that does not need access to the local network,
please open an issue without the details and we will get in touch.
