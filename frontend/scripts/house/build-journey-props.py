"""Build meter-scale assets with Blender: blender -b --python build-journey-props.py."""

from math import atan2, cos, hypot, pi, sin, tau
from pathlib import Path

import bpy
from mathutils import Vector


ASSETS = Path(__file__).resolve().parents[2] / "public" / "assets" / "house"


def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def material(name, color, roughness, metallic=0, transmission=0, ior=1.45):
    result = bpy.data.materials.new(name)
    result.diffuse_color = (*color, 1)
    result.use_nodes = True
    shader = result.node_tree.nodes.get("Principled BSDF")
    for key, value in (
        ("Base Color", (*color, 1)), ("Roughness", roughness),
        ("Metallic", metallic), ("Transmission Weight", transmission), ("IOR", ior),
    ):
        shader.inputs[key].default_value = value
    return result


def group(name, location=(0, 0, 0), parent=None):
    node = bpy.data.objects.new(name, None)
    bpy.context.collection.objects.link(node)
    node.parent = parent
    node.location = location
    return node


def box(name, position, dimensions, surface, parent, bevel=0.002):
    bpy.ops.mesh.primitive_cube_add(size=1)
    obj = bpy.context.object
    obj.name = name
    obj.parent = parent
    obj.location = position
    obj.scale = dimensions
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    obj.data.materials.append(surface)
    if bevel:
        edge = obj.modifiers.new("Rounded manufactured edges", "BEVEL")
        edge.width = bevel
        edge.segments = 2
        obj.modifiers.new("Weighted surface normals", "WEIGHTED_NORMAL")
    return obj


def lathe(name, profile, surface, parent, count=48):
    vertices = [
        (radius * cos(tau * i / count), radius * sin(tau * i / count), height)
        for radius, height in profile for i in range(count)
    ]
    faces = [
        (j * count + i, j * count + (i + 1) % count,
         ((j + 1) % len(profile)) * count + (i + 1) % count,
         ((j + 1) % len(profile)) * count + i)
        for j in range(len(profile)) for i in range(count)
    ]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    obj.parent = parent
    mesh.materials.append(surface)
    for polygon in mesh.polygons:
        polygon.use_smooth = True
    return obj


def export(name):
    bpy.ops.export_scene.gltf(
        filepath=str(ASSETS / f"{name}.glb"), export_format="GLB",
        export_apply=True, export_cameras=False, export_lights=False,
    )


def panel(name, vertices, surface, parent, thickness=0.006):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], [tuple(range(len(vertices)))])
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    obj.parent = parent
    mesh.materials.append(surface)
    obj.modifiers.new("Panel thickness", "SOLIDIFY").thickness = thickness
    return obj


def build_suv():
    reset()
    bpy.ops.import_scene.gltf(filepath=str(ASSETS / "journey-sedan.glb"))
    body = bpy.data.objects["TravelCar"]
    # Shape the upper cabin in world space while preserving wheel centers,
    # seat placement, and every door pivot and hand contact below the beltline.
    bpy.context.view_layer.update()
    for obj in body.children_recursive:
        if obj.type != "MESH":
            continue
        obj.data = obj.data.copy()
        inverse = obj.matrix_world.inverted()
        for vertex in obj.data.vertices:
            point = obj.matrix_world @ vertex.co
            above_belt = min(1, max(0, (point.z - 0.95) / 0.55))
            rear = min(1, max(0, (0.15 - point.x) / 1.3))
            point.x -= 0.40 * rear * above_belt
            if obj.name == "Crowned roof":
                point.x -= 0.62 * min(1, max(0, (-0.30 - point.x) / 0.87))
            point.z += (0.12 + 0.13 * rear) * above_belt
            vertex.co = inverse @ point
    trim = material("Satin graphite roof and lower trim", (0.033, 0.039, 0.043), 0.38, 0.35)
    paint = bpy.data.materials["Ocean metallic enamel"]
    glass = bpy.data.materials["Tinted safety glass"]
    # The extended roof terminates in a hatch above the existing bumper.
    bpy.data.objects.remove(bpy.data.objects["Laminated windshield.001"], do_unlink=True)
    hatch = group("RearHatch", (-1.79, 0, 1.65), body)
    panel("Heated rear safety glass", [
        (0.00, -0.64, 0), (0.00, 0.64, 0),
        (-0.38, 0.76, -0.50), (-0.38, -0.76, -0.50),
    ], glass, hatch)
    panel("Sculpted liftgate panel", [
        (-0.38, -0.76, -0.50), (-0.38, 0.76, -0.50),
        (-0.51, 0.89, -0.92), (-0.51, -0.89, -0.92),
    ], paint, hatch, 0.017)
    box("Liftgate handle", (-0.46, 0, -0.69), (0.037, 0.22, 0.04), trim, hatch, 0.008)
    bpy.context.view_layer.update()
    roof = bpy.data.objects["Crowned roof"]
    roof_vertices = [roof.matrix_world @ vertex.co for vertex in roof.data.vertices]
    rear_edge = min(vertex.x for vertex in roof_vertices)
    front_edge = max(vertex.x for vertex in roof_vertices)
    roof_inverse = roof.matrix_world.inverted()
    down = roof_inverse.to_3x3() @ Vector((0, 0, -1))
    for side in (-1, 1):
        panel("Rear quarter glazing", [
            (-1.09, side * 0.68, 1.63),
            (-1.72, side * 0.65, 1.645),
            (-1.99, side * 0.765, 1.19),
            (-1.19, side * 0.829, 1.135),
        ], glass, body)
        panel("Rear quarter shoulder", [
            (-1.19, side * 0.829, 1.135),
            (-1.99, side * 0.765, 1.19),
            (-2.25, side * 0.881, 0.89),
            (-1.19, side * 0.875, 0.94),
        ], paint, body)
        panel("Rear hatch pillar", [
            (-1.72, side * 0.65, 1.645),
            (-1.80, side * 0.65, 1.645),
            (-2.17, side * 0.77, 1.145),
            (-1.99, side * 0.765, 1.19),
        ], trim, body)
        # Edges sit outside the tire walls, leaving clearance for rotating tires.
        box("Rocker protection", (-0.22, side * 0.87, 0.34), (1.92, 0.07, 0.13), trim, body, 0.026)
        for axle in (-1.36, 1.38):
            wheel_arch = group("Wheel arch cladding", (axle, side * 0.893, 0.34), body)
            vertices = []
            for i in range(25):
                angle = pi * i / 24
                for radius in (0.357, 0.402):
                    vertices.append((radius * cos(angle), 0, radius * sin(angle)))
            faces = [(2*i, 2*i+1, 2*i+3, 2*i+2) for i in range(24)]
            mesh = bpy.data.meshes.new("Wheel arch strip")
            mesh.from_pydata(vertices, [], faces)
            mesh.update()
            strip = bpy.data.objects.new("Textured wheel arch", mesh)
            bpy.context.collection.objects.link(strip)
            strip.parent = wheel_arch
            mesh.materials.append(trim)
            strip.modifiers.new("Molded thickness", "SOLIDIFY").thickness = 0.012
        supports = []
        for fraction in (0.25, 0.75):
            x = rear_edge + (front_edge - rear_edge) * fraction
            y = side * 0.49
            hit, local, _, _ = roof.ray_cast(roof_inverse @ Vector((x, y, 3)), down)
            if not hit:
                raise RuntimeError("Roof rail support must contact the roof")
            height = (roof.matrix_world @ local).z
            box("Roof rail mounting foot", (x, y, height + 0.022), (0.115, 0.058, 0.065), trim, body, 0.015)
            supports.append(Vector((x, y, height + 0.06)))
        start, finish = supports
        span = finish - start
        rail = box("Roof rail", (start + finish) * 0.5, (hypot(span.x, span.z) + 0.15, 0.058, 0.032), trim, body, 0.015)
        rail.rotation_euler.y = -atan2(span.z, span.x)
    group("SteeringGripLeft", (0.36, 0.545, 0.975), body)
    group("SteeringGripRight", (0.36, 0.255, 0.975), body)
    export("journey-suv")


def build_glass():
    reset()
    root = group("CareWaterGlass")
    glass = material("Clear borosilicate glass", (0.97, 0.992, 0.997), 0.077, transmission=1, ior=1.47)
    water = material("Drinking water", (0.86, 0.94, 0.97), 0.055, transmission=1, ior=1.333)
    # Closed wall profile with a thick base and rounded rim. A tiny center
    # radius avoids collapsed faces in both the glass and liquid meshes.
    lathe("Glass vessel and rim", [
        (0.0001, 0), (0.037, 0), (0.041, 0.003), (0.043, 0.013),
        (0.0475, 0.108), (0.048, 0.111), (0.0465, 0.113),
        (0.0448, 0.111), (0.0443, 0.106), (0.039, 0.016),
        (0.037, 0.011), (0.0001, 0.011),
    ], glass, root)
    lathe("Water fill and curved meniscus", [
        (0.0001, 0.012), (0.0385, 0.012), (0.0424, 0.071),
        (0.0422, 0.072), (0.040, 0.0708), (0.0001, 0.0708),
    ], water, root)
    export("water-glass")


def build_medicine():
    reset()
    root = group("MedicinePackages")
    paper = material("Matte coated paperboard", (0.88, 0.91, 0.83), 0.68)
    teal = material("Mineral teal printed ink", (0.014, 0.19, 0.16), 0.66)
    gray = material("Graphite printed ink", (0.06, 0.09, 0.09), 0.7)
    foil = material("Brushed blister foil", (0.62, 0.66, 0.69), 0.32, 0.78)
    pvc = material("Clear molded blister shell", (0.92, 0.95, 0.97), 0.26, transmission=0.76)
    tablet = material("Ivory tablet", (0.92, 0.87, 0.78), 0.64)
    for index, position in enumerate(((-0.07, 0.015, 0), (0.067, -0.038, 0))):
        carton = group(f"MedicineCarton{index + 1}", position, root)
        carton.rotation_euler.z = (-0.16, 0.22)[index]
        box("Sealed carton", (0, 0, 0.021), (0.126, 0.063, 0.042), paper, carton, 0.002)
        box("Printed color band", (-0.041, 0, 0.0422), (0.035, 0.062, 0.0003), teal, carton, 0)
        for row, width in enumerate((0.038, 0.047, 0.027)):
            box("Printed information line", (0.014, 0.011 - row * 0.007, 0.0423),
                (width, 0.0013, 0.0003), gray, carton, 0)
    blister = group("BlisterPack", (0.015, 0.060, 0), root)
    blister.rotation_euler.z = -0.17
    box("Sealed aluminum sheet", (0, 0, 0.0012), (0.099, 0.043, 0.0024), foil, blister, 0.001)
    for i in range(5):
        for j in (-1, 1):
            position = ((i - 2) * 0.017, j * 0.010, 0.002)
            capsule = group("Blister cavity", position, blister)
            if i == 0 and j == -1:
                pieces = [
                    lathe("Tablet", [(0.0001, 0), (0.006, 0), (0.007, 0.002),
                                     (0.0058, 0.004), (0.0001, 0.004)], tablet, capsule, 24),
                    lathe("Molded cavity", [(0.008, 0), (0.008, 0.002), (0.0077, 0.004),
                                           (0.005, 0.006), (0.0001, 0.006)], pvc, capsule, 24),
                ]
            else:
                for source in pieces:
                    instance = source.copy()
                    instance.parent = capsule
                    bpy.context.collection.objects.link(instance)
    export("medicine-packages")


build_suv()
build_glass()
build_medicine()
