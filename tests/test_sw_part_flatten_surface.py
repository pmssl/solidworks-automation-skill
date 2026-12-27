"""Offline contracts for native Surface Flatten."""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import sw_part


class Entity:
    def __init__(self): self.calls = []
    def Select4(self, append, data): self.calls.append((append, data.Mark)); return True


class SelectionData:
    Mark = 0


class SelectionManager:
    def CreateSelectData(self): return SelectionData()


class Feature:
    Name = "Surface-Flatten1"
    def GetTypeName2(self): return "FlattenSurface"
    def GetErrorCode(self): return 0
    def GetDefinition(self): return self.definition


class Definition:
    AccuracyFactor = 3
    Faces = (object(),)
    FixPointVertex = object()
    KeepInternalControlCurves = False
    ShouldMakeTears = False
    GuideEdges = ()
    TearEdges = ()
    MapEdges = ()
    def AccessSelections(self, model, component): return True
    def ReleaseSelectionAccess(self): return None


class Manager:
    def __init__(self): self.calls = []; self.feature = Feature()
    def InsertFlattenSurface(self, accuracy): self.calls.append((accuracy,)); return self.feature
    def InsertFlattenSurface2(self, *args): self.calls.append(args); return self.feature


class Model:
    def __init__(self):
        self.FeatureManager = Manager()
        self.SelectionManager = SelectionManager()
        self.SketchManager = type("SketchManager", (), {"ActiveSketch": None})()
    def FirstFeature(self): return None
    def ClearSelection2(self, all_items): pass


class FlattenSurfaceTests(unittest.TestCase):
    def test_creation_marks_and_signature(self):
        model, face, vertex = Model(), Entity(), Entity()
        feature = sw_part.flatten_surface(
            model, face, vertex, accuracy_factor=3,
        )
        self.assertIs(feature, model.FeatureManager.feature)
        self.assertEqual(face.calls, [(False, 1)])
        self.assertEqual(vertex.calls, [(True, 16)])
        self.assertEqual(model.FeatureManager.calls, [(3, False)])

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            sw_part.flatten_surface(Model(), (), Entity())
        with self.assertRaises(ValueError):
            sw_part.flatten_surface(Model(), Entity(), None)
        with self.assertRaises(ValueError):
            sw_part.flatten_surface(Model(), Entity(), Entity(), accuracy_factor=11)

    def test_point_on_edge_sets_and_reads_marked_pick_coordinates(self):
        model, face, edge = Model(), Entity(), Entity()
        model.FeatureManager.feature.definition = Definition()
        point = (0.006, 0.008, 0.0)
        edge.GetCurve = lambda: object()
        edge.GetClosestPointOn = lambda *xyz: (*point, 0.5, 0.0)
        calls = []
        model.SelectionManager.SetSelectionPoint2 = lambda *args: calls.append(args) or True
        model.SelectionManager.GetSelectionPoint2 = lambda index, mark: calls[-1][2:]
        feature = sw_part.flatten_surface(model, face, edge, anchor_point=point)
        self.assertIs(feature, model.FeatureManager.feature)
        self.assertEqual(edge.calls, [(True, 16)])
        self.assertEqual(calls, [(1, 16, *point)])
        self.assertEqual(model.FeatureManager.calls, [(5, False)])
        with self.assertRaisesRegex(ValueError, "must lie on the supplied edge"):
            sw_part.flatten_surface(model, face, edge, anchor_point=(0.0, 0.0, 0.0))
        self.assertEqual(model.FeatureManager.calls, [(5, False)])

    def test_maps_and_tears_have_distinct_roles_and_enable_native_tears(self):
        model, face, vertex = Model(), Entity(), Entity()
        mapped, tear = Entity(), Entity()
        definition = Definition()
        definition.MapEdges = (object(),)
        definition.TearEdges = (object(),)
        definition.ShouldMakeTears = True
        model.FeatureManager.feature.definition = definition
        feature = sw_part.flatten_surface(
            model, face, vertex, accuracy_factor=3, map_edges=mapped, tear_edges=[tear],
        )
        self.assertIs(feature, model.FeatureManager.feature)
        self.assertEqual(face.calls, [(False, 1)])
        self.assertEqual(vertex.calls, [(True, 16)])
        self.assertEqual(mapped.calls, [(True, 4)])
        self.assertEqual(tear.calls, [(True, 8)])
        self.assertEqual(model.FeatureManager.calls, [(3, True)])

    def test_rejects_feature_if_requested_control_edge_was_dropped(self):
        model = Model()
        model.FeatureManager.feature.definition = Definition()
        with self.assertRaisesRegex(RuntimeError, "did not retain the requested control edges"):
            sw_part.flatten_surface(model, Entity(), Entity(), map_edges=Entity())
        self.assertEqual(model.FeatureManager.calls, [(5, False)])

    def test_guide_edge_uses_legacy_api_and_requires_readback(self):
        model, face, vertex, guide = Model(), Entity(), Entity(), Entity()
        definition = Definition()
        model.FeatureManager.feature.definition = definition
        with self.assertRaisesRegex(RuntimeError, "did not retain the requested control edges"):
            sw_part.flatten_surface(model, face, vertex, guide_edges=guide)
        definition.GuideEdges = (guide,)
        feature = sw_part.flatten_surface(model, face, vertex, guide_edges=guide)
        self.assertIs(feature, model.FeatureManager.feature)
        self.assertEqual(guide.calls, [(True, 2), (True, 2)])
        self.assertEqual(model.FeatureManager.calls, [(5,), (5,)])

    def test_guide_cannot_be_combined_with_map_or_tear_options(self):
        for options in ({"map_edges": Entity()}, {"tear_edges": Entity()}, {"use_tears": True}):
            with self.subTest(options=options):
                model, face = Model(), Entity()
                with self.assertRaises(ValueError):
                    sw_part.flatten_surface(model, face, Entity(), guide_edges=Entity(), **options)
                self.assertEqual(model.FeatureManager.calls, [])
                self.assertEqual(face.calls, [])

    def test_evidence(self):
        feature = Feature()
        feature.definition = Definition()
        evidence = sw_part.flatten_surface_evidence(feature, object())
        self.assertEqual(evidence["accuracy_factor"], 3)
        self.assertEqual(evidence["face_count"], 1)
        self.assertTrue(evidence["has_anchor_vertex"])
        self.assertFalse(evidence["should_make_tears"])

    def test_accuracy_edit_commits_and_reads_back(self):
        model = Model()
        feature = model.FeatureManager.feature
        feature.definition = Definition()
        events = []

        def modify(data, owner, component):
            self.assertIs(data, feature.definition)
            self.assertIs(owner, model)
            events.append(data.AccuracyFactor)
            return True

        feature.ModifyDefinition = modify
        model.ForceRebuild3 = lambda top_only: events.append(top_only) or True
        evidence = sw_part.set_flatten_surface_accuracy(model, feature, 8)
        self.assertEqual(events, [8, False])
        self.assertEqual(evidence["accuracy_factor"], 8)

    def test_rejected_accuracy_edit_releases_selections(self):
        model = Model()
        feature = model.FeatureManager.feature
        feature.definition = Definition()
        released = []
        feature.definition.ReleaseSelectionAccess = lambda: released.append(True)
        feature.ModifyDefinition = lambda data, owner, component: False
        with self.assertRaisesRegex(RuntimeError, "did not apply"):
            sw_part.set_flatten_surface_accuracy(model, feature, 8)
        self.assertEqual(released, [True])


if __name__ == "__main__":
    unittest.main()
