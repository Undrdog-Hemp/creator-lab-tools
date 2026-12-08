# Local background-removal setup

Use `person_setup.py` when Green screen needs to keep a creator visible while replacing an ordinary filmed background with B-roll. It prepares a separate local Python environment and verifies the selected model. It does not open media, make an edit, change the original footage, or judge the quality of a cutout.

This setup uses **64-bit Python 3.11** and **MediaPipe 1.2.3**. Its supported computers are Windows x64, Apple Silicon Macs running macOS 11 or later, and Linux x64 with glibc 2.28 or later. Intel Macs and other architectures are not supported by this helper. The exact runtime's available wheels are listed on the [official release page](https://pypi.org/project/mediapipe/1.2.3/#files).

Before running a downloaded helper, verify it against the Creator Lab helper manifest supplied by the MCP. Use absolute local paths for every argument below; quoted placeholders stand for paths you select on your computer. The helper works outside HQ and does not need company credentials.

## Reuse an existing setup

If you already have this isolated environment and model, check them first:

```text
python "ABS/person_setup.py" check --venv "ABS/person-runtime" --model-dir "ABS/person-models"
```

The selected environment must have its own Python 3.11, system packages disabled, and exactly MediaPipe 1.2.3. The model directory must contain `selfie_segmenter.tflite` with the fingerprint below. A successful result returns `status: person_runtime_verified`, the exact `runtime_python` and `model_path`, and the actual installed package versions. Pass those returned paths to the renderer; do not depend on whichever Python happens to be on your shell's path.

`check` reads the selected files and imports the runtime. It does not install packages, fetch models, or change configuration. It does not run segmentation on an image; `segmentation_quality` remains `unverified`.

## Prepare a new setup

Choose an existing Python 3.11 executable and two **new, separate folders whose parents already exist**. The helper never installs globally or repairs an existing environment in place. Select ordinary local folders rather than network shares, symbolic links, redirected folders, or Windows alternate streams.

First show the plan:

```text
python "ABS/person_setup.py" install --python "ABS/python3.11" --venv "ABS/person-runtime" --model-dir "ABS/person-models"
```

On Windows, the selected executable usually ends in `python.exe`. On macOS or Linux it may be named `python3.11`. Ordinary executable symlinks are supported; the managed environment and model folders must not be symlinks.

Without `--approve`, this command only checks the selected Python and prints the exact destinations, installation commands, download URL, expected bytes and SHA-256. Review the plan and the privacy notice below. After approving that plan, run the same command with `--approve`:

```text
python "ABS/person_setup.py" install --python "ABS/python3.11" --venv "ABS/person-runtime" --model-dir "ABS/person-models" --approve
```

The approved command creates the isolated environment, installs `mediapipe==1.2.3` from PyPI using prebuilt wheels, and downloads the fixed model. Runtime dependencies are resolved by pip and their actual versions are reported; this is not a complete lockfile of all transitive dependencies. The environment creation and package installation have time limits of 120 and 900 seconds. The small model download also has size and time limits, rejects redirects, and is published only after its bytes match the pinned fingerprint.

Success returns `status: person_setup_verified`. It verifies environment isolation, the installed segmentation API, and model integrity. It does not assert that a particular video's hair, hands, clothing or edges look correct. Run a short representative sample through the supplied renderer and inspect its cutout before rendering the whole ad. The [rendering guide](render-ad.md) describes that workflow.

If setup fails, it returns a JSON error and leaves any newly created environment available for inspection. It never deletes or replaces existing folders, models or source media. A model with the wrong hash is not published. Use `check` for a complete existing setup; retry a failed installation only with newly selected folders. Filesystem and command errors avoid echoing internal command output or credentials. No API key is needed.

## Model and privacy

The selected model is Google's square **SelfieSegmenter**, float16 version 1, with a 256 × 256 input. Its immutable object generation is pinned:

- File: `selfie_segmenter.tflite`
- Bytes: `249537`
- SHA-256: `191ac9529ae506ee0beefa6b2c945a172dab9d07d1e802a290a4e4038226658b`
- [Exact model download](https://storage.googleapis.com/mediapipe-models/image_segmenter/selfie_segmenter/float16/1/selfie_segmenter.tflite?generation=1683436452886295)

The [official model card](https://storage.googleapis.com/mediapipe-assets/Model%20Card%20MediaPipe%20Selfie%20Segmentation.pdf) licenses this model under Apache 2.0. It describes limits with thin features, low light, fast movement and multiple people; visual review remains necessary. The [MediaPipe package](https://pypi.org/project/mediapipe/1.2.3/) also lists Apache 2.0. See the [Image Segmenter documentation](https://developers.google.com/edge/mediapipe/solutions/vision/image_segmenter) for model behavior.

Approved setup contacts PyPI and its file host for runtime wheels, and Google's storage host for this model. Setup sends no media. Google's [MediaPipe privacy notice](https://pypi.org/project/mediapipe/1.2.3/#privacy-notice) says input images and video are processed on the device, while MediaPipe Tasks sends performance and utilization metrics to Google. The [MediaPipe terms](https://developers.google.com/edge/mediapipe/legal/tos) also describe periodic service contacts and usage metadata. No supported opt-out was verified. Read these notices before approving the dependency: local image processing is not a promise of zero network activity. This helper does not modify firewall rules, operating-system settings or shell profiles.
