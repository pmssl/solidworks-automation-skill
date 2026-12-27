"""Diagnose native design-table creation and configuration application through COM."""

from pathlib import Path
import argparse
import os
import sys
from tempfile import TemporaryDirectory

import pythoncom
from pywintypes import com_error
from win32com.client import DispatchEx, gencache

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import sw_part
from scripts.sw_connect import connect_solidworks, get_com_member, new_document, open_document, save_document
from scripts.sw_document_data import apply_configuration_family
from tests.native_split_persistence_live_smoke import connect_by_pid


def make_workbook(path, base_name, dimension):
    excel = DispatchEx("Excel.Application")
    try:
        excel.DisplayAlerts = False
        book = excel.Workbooks.Add()
        try:
            book.Worksheets(1).Range("A1:B4").Value = (
                ("Design Table", None), (None, dimension), (base_name, 12), ("Tall", 20),
            )
            book.SaveAs(str(path), 56)
        finally:
            book.Close(False)
    finally:
        excel.Quit()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--diagnostic", action="store_true")
    parser.add_argument("--embedded", action="store_true")
    parser.add_argument("--legacy-reopen", action="store_true")
    parser.add_argument("--process-id", type=int)
    parser.add_argument("--preconfigured", action="store_true")
    parser.add_argument("--save-source", action="store_true")
    parser.add_argument("--update", action="store_true")
    args = parser.parse_args()
    if not args.diagnostic or os.environ.get("SW_RUN_DESIGN_TABLE_DIAGNOSTIC") != "1":
        raise RuntimeError("Design-table diagnostic requires --diagnostic and SW_RUN_DESIGN_TABLE_DIAGNOSTIC=1")
    if args.preconfigured and not args.embedded:
        parser.error("--preconfigured requires --embedded")
    if args.legacy_reopen and (args.embedded or args.process_id is None):
        parser.error("--legacy-reopen requires --process-id and external import")
    sw = connect_by_pid(args.process_id) if args.process_id is not None else connect_solidworks(wait_seconds=1)[0]
    if get_com_member(sw, "GetDocumentCount"):
        raise RuntimeError("Run this design-table diagnostic in an empty SolidWorks session")
    if args.legacy_reopen:
        sw.Visible = False
    with TemporaryDirectory(prefix="sw-design-table-", ignore_cleanup_errors=True) as directory:
        model = new_document(sw, "part")
        title = get_com_member(model, "GetTitle")
        try:
            with sw_part.sketch(model, "Front Plane") as sketch:
                sw_part.sketch_rectangle(model, 0, 0, .04, .03)
            feature = sw_part.extrude_boss_midplane(model, sketch, .012)
            feature.Name = "DesignBoss"
            dimension = f"D1@{feature.Name}"
            base_name = model.ConfigurationManager.ActiveConfiguration.Name
            if args.preconfigured:
                apply_configuration_family(model, ({
                    "name": "ExistingShort", "dimensions_mm": {dimension: 8},
                },))
                names = tuple(get_com_member(model, "GetConfigurationNames"))
                if set(names) != {base_name, "ExistingShort"}:
                    raise RuntimeError(f"Expected two configurations before creation: {names!r}")
                if get_com_member(model.Extension, "HasDesignTable"):
                    raise RuntimeError("The preconfigured test model already has a design table")
                print("configurations before creation", names, flush=True)
            if args.save_source or args.legacy_reopen:
                source = Path(directory) / "DesignSource.SLDPRT"
                if not save_document(model, str(source)):
                    raise RuntimeError("could not save the temporary design-table source")
                title = get_com_member(model, "GetTitle")
            if args.embedded:
                print("creating embedded design table", flush=True)
                try:
                    model.InsertFamilyTableNew()
                except com_error:
                    table = sw_part._safe_com_member(model, "GetDesignTable")
                    extension = sw_part._safe_com_member(model, "Extension")
                    exists = sw_part._safe_com_member(extension, "HasDesignTable")
                    print("state after creation error", {
                        "exists": exists,
                        "active": sw_part._safe_com_member(table, "IsActive"),
                        "rows": sw_part._safe_com_member(table, "GetTotalRowCount"),
                    }, flush=True)
                    raise
            else:
                workbook = Path(directory) / "DesignTable.xls"
                make_workbook(workbook, base_name, dimension)
                print("importing workbook", workbook, flush=True)
                import_model = model
                if args.legacy_reopen:
                    api = gencache.EnsureModule(
                        "{83A33D31-27C5-11CE-BFD4-00400513BB57}", 0, 33, 0,
                    )
                    import_model = api.IModelDoc(model._oleobj_.QueryInterface(
                        api.IModelDoc.CLSID, pythoncom.IID_IDispatch,
                    ))
                imported = import_model.InsertFamilyTableOpen(str(workbook))
                print("InsertFamilyTableOpen returned:", imported, flush=True)
            table = get_com_member(model, "GetDesignTable")
            if args.legacy_reopen:
                if not imported or not get_com_member(model.Extension, "HasDesignTable"):
                    raise RuntimeError("The external workbook did not create a native design table")
                if get_com_member(table, "IsActive"):
                    print("Initial UpdateTable returned:", table.UpdateTable(2, True), flush=True)
                if not save_document(model):
                    raise RuntimeError("Could not persist the imported design table")
                sw.QuitDoc(title)
                model = open_document(sw, str(source), silent=True, raise_on_error=True)
                title = get_com_member(model, "GetTitle")
                if not get_com_member(model.Extension, "HasDesignTable"):
                    raise RuntimeError("The imported native design table did not survive reopening")
                table = get_com_member(model, "GetDesignTable")
                worksheet = table.EditTable2(True)
                if worksheet is None:
                    raise RuntimeError("The reopened design table did not expose a worksheet")
                try:
                    imported_rows = worksheet.Range("A1:B4").Value2
                    if imported_rows[1][1] != dimension or imported_rows[3][0] != "Tall":
                        raise RuntimeError(f"Unexpected imported worksheet contents: {imported_rows!r}")
                    worksheet.Range("A1:B4").Value2 = (
                        (None, dimension), (base_name, 13), ("Tall", 22), (None, None),
                    )
                finally:
                    del worksheet
                if not table.UpdateTable(2, True):
                    raise RuntimeError("SolidWorks rejected the rewritten design table")
                if not save_document(model):
                    raise RuntimeError("Could not save the applied design-table configurations")
                sw.QuitDoc(title)
                model = open_document(sw, str(source), read_only=True, silent=True, raise_on_error=True)
                title = get_com_member(model, "GetTitle")
                table = get_com_member(model, "GetDesignTable")
                if get_com_member(table, "LinkToFile"):
                    raise RuntimeError("Expected an embedded design table after reopening")
                print("Verifying reopened configurations", flush=True)
            elif not get_com_member(table, "IsActive"):
                exists = get_com_member(model.Extension, "HasDesignTable")
                raise RuntimeError(f"SolidWorks did not open an active design table: exists={exists}")
            if not args.legacy_reopen:
                print("active table row count:", get_com_member(table, "GetTotalRowCount"), flush=True)
            if args.embedded:
                worksheet = get_com_member(table, "Worksheet")
                if worksheet is None:
                    raise RuntimeError("The active design table did not expose an Excel worksheet")
                try:
                    rows = (
                        ("Design Table", None), (None, dimension), (base_name, 12), ("Tall", 20),
                    )
                    if args.preconfigured:
                        rows += (("ExistingShort", 8),)
                    worksheet.Range(f"A1:B{len(rows)}").Value = rows
                finally:
                    del worksheet
            if args.update and not args.legacy_reopen:
                typed_table = sw_part._typed_sldworks_interface(table, "IDesignTable")
                print("applying design table with UpdateTable", flush=True)
                # swDesignTableUpdateOptions_e.swUpdateDesignTableAll
                print("UpdateTable returned:", typed_table.UpdateTable(2, True), flush=True)
            if get_com_member(table, "IsActive"):
                print("closing active design table", flush=True)
                get_com_member(model, "CloseFamilyTable")
            names = tuple(get_com_member(model, "GetConfigurationNames"))
            table = get_com_member(model, "GetDesignTable")
            active = get_com_member(table, "IsActive") if table is not None else None
            exists = get_com_member(model.Extension, "HasDesignTable")
            print("HasDesignTable:", exists, flush=True)
            expected_configurations = (
                ((base_name, 13), ("Tall", 22)) if args.legacy_reopen
                else ((base_name, 12), ("Tall", 20))
            )
            if args.preconfigured:
                expected_configurations += (("ExistingShort", 8),)
            if not exists or active is not False:
                raise RuntimeError(f"Design table did not apply on close: exists={exists}, active={active!r}")
            for name, millimeters in expected_configurations:
                if name not in names:
                    raise RuntimeError(f"Design table did not retain configuration {name!r}: {names!r}")
                model.ShowConfiguration2(name)
                rebuilt = model.ForceRebuild3(False)
                depth = get_com_member(model.Parameter(dimension), "SystemValue") * 1000
                bodies = get_com_member(model, "GetBodies2", 0, False)
                volume = sum(get_com_member(body, "GetMassProperties", 1.0)[3] for body in bodies) * 1e9
                if (model.ConfigurationManager.ActiveConfiguration.Name != name or not rebuilt
                        or abs(depth - millimeters) > 1e-6
                        or abs(volume - 1200 * millimeters) > 1e-4):
                    raise RuntimeError(f"Design-table configuration {name!r}: depth={depth}, volume={volume}")
                print(name, depth, volume, flush=True)
        finally:
            operation_failed = sys.exc_info()[0] is not None
            try:
                try:
                    table = get_com_member(model, "GetDesignTable")
                    if table is not None and get_com_member(table, "IsActive"):
                        print("closing active table during cleanup", flush=True)
                        get_com_member(model, "CloseFamilyTable")
                finally:
                    sw.QuitDoc(title)
            except Exception:
                if not operation_failed:
                    raise
    if get_com_member(sw, "GetDocumentCount"):
        raise RuntimeError("The temporary design-table part is still open")


if __name__ == "__main__":
    main()
