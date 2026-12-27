# Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
import os
import tempfile

# Set before deskwitness is imported, so that tests never touch a person's settings.
os.environ["DESKWITNESS_CONFIG"] = tempfile.mkdtemp(prefix="deskwitness-test-")
os.environ["DESKWITNESS_DATA"] = tempfile.mkdtemp(prefix="deskwitness-data-")
