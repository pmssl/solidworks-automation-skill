"""Verify named-part Split creation and save/reopen on an isolated SolidWorks process."""

import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pythoncom
from win32com.client import Dispatch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import sw_part
from scripts.sw_connect import get_com_member, new_document, open_document, save_document
from tests.native_split_body_live_smoke import multiple_body_fixture, volume_mm3


def connect_by_pid(process_id):
    table = pythoncom.GetRunningObjectTable()
    context = pythoncom.CreateBindCtx(0)
    expected = f"solidworks_pid_{process_id}"
    for moniker in table.EnumRunning():
        try:
            name = moniker.GetDisplayName(context, None)
        except pythoncom.com_error:
            continue
        if name.lower() == expected:
            raw = table.GetObject(moniker).QueryInterface(pythoncom.IID_IDispatch)
            app = Dispatch(raw)
            if get_com_member(app, "GetProcessID") == process_id:
                return app
    raise RuntimeError(f"SolidWorks process {process_id} is unavailable")


def split_evidence(model, feature):
    assert model.ForceRebuild3(False)
    assert get_com_member(feature, "GetTypeName2") == "Split"
    assert get_com_member(feature, "GetErrorCode") == 0
    assert not get_com_member(get_com_member(feature, "GetDefinition"), "Consume")
    result = []
    for body in get_com_member(model, "GetBodies2", 0, False):
        box = get_com_member(body, "GetBodyBox")
        result.append((round(box[0] * 1000, 6), round(box[3] * 1000, 6),
                       round(volume_mm3(body), 6)))
    expected = [
        (-20, 5, 5000), (-20, 5, 15000), (5, 10, 1000),
        (5, 10, 3000), (10, 20, 2000), (10, 20, 6000),
    ]
    assert sorted(result) == expected, result
    return expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--process-id", type=int, required=True)
    args = parser.parse_args()
    app = connect_by_pid(args.process_id)
    if get_com_member(app, "GetDocumentCount"):
        raise RuntimeError("Run this regression in an empty diagnostic SolidWorks session")
    with TemporaryDirectory(prefix="sw-split-persistence-") as directory:
        path = Path(directory) / "split-source.SLDPRT"
        model = new_document(app, "part")
        try:
            planes = multiple_body_fixture(model)
            assert save_document(model, str(path)) and path.stat().st_size > 0
            result = sw_part.split_bodies(model, planes)
            feature = result["feature"]
            name = get_com_member(feature, "Name")
            before = split_evidence(model, feature)
            assert save_document(model)
        finally:
            app.QuitDoc(get_com_member(model, "GetTitle"))
        model = open_document(app, str(path), silent=True, raise_on_error=True)
        try:
            feature = get_com_member(model, "FeatureByName", name)
            reopened = split_evidence(model, feature)
            assert reopened == before
        finally:
            app.QuitDoc(get_com_member(model, "GetTitle"))
        assert list(path.parent.glob("*.SLDPRT")) == [path]
        print(json.dumps({"reopened": True, "regions_x_mm_and_volume_mm3": reopened}))
    assert get_com_member(app, "GetDocumentCount") == 0


if __name__ == "__main__":
    main()
