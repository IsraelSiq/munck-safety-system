"""Geometria da cena e projeção na câmera (eixos de imagem à direita e para baixo)."""

import math

import numpy as np


def signed_zone_distances(x, y, truck_length, chassis_width, radius, margin):
    center_x = x + truck_length / 2
    dx, dy = abs(center_x) - truck_length / 2, abs(y) - chassis_width / 2
    chassis_sdf = math.hypot(max(dx, 0), max(dy, 0)) + min(max(dx, dy), 0)
    return {"attention": radius - math.hypot(center_x, y), "critical": margin - chassis_sdf}


def clip_polygon(vertices, distance):
    result = []
    if not len(vertices):
        return result
    a = vertices[-1]
    da = distance(a)
    for b in vertices:
        db = distance(b)
        if (db >= 0) != (da >= 0):
            result.append(a + (b - a) * (da / (da - db)))
        if db >= 0:
            result.append(b)
        a, da = b, db
    return result


def transform(vertices, matrix):
    return np.asarray(vertices) @ matrix[:3, :3].T + matrix[:3, 3]


def project(points, intrinsics):
    uvw = np.asarray(points) @ intrinsics.T
    return uvw[..., :2] / uvw[..., 2:3]


def project_zone(vertices, extrinsics, intrinsics, near, width, height):
    points = clip_polygon(transform(vertices, extrinsics), lambda p: p[2] - near)
    if not points:
        return []
    points = project(points, intrinsics) / [width, height]
    for axis in (0, 1):
        points = clip_polygon(points, lambda p, axis=axis: p[axis])
        points = clip_polygon(points, lambda p, axis=axis: 1 - p[axis])
    result = []
    for point in points:
        point = tuple(float(v) for v in np.clip(point, 0, 1))
        if point not in result:
            result.append(point)
    return [{"x": x, "y": y} for x, y in result]


def bbox_mask(mask):
    y, x = np.where(mask)
    if not x.size:
        return None
    height, width = mask.shape
    return [x.min() / width, y.min() / height, (x.max() + 1) / width, (y.max() + 1) / height]


def amodal_pixels(projected, triangle_indices, width, height):
    """Rasteriza a união de triângulos sem oclusores no espaço de pixels da câmera."""
    triangles = projected[triangle_indices]
    minimum = triangles.min(axis=1)
    maximum = triangles.max(axis=1)
    count = 0
    x0, y0 = np.maximum(0, np.floor(minimum.min(axis=0))).astype(int)
    x1, y1 = np.minimum([width, height], np.ceil(maximum.max(axis=0))).astype(int)
    for y in range(y0, y1, 16):
        for x in range(x0, x1, 16):
            xmax, ymax = min(x + 16, x1), min(y + 16, y1)
            local = (
                (minimum[:, 0] < xmax) & (minimum[:, 1] < ymax)
                & (maximum[:, 0] > x) & (maximum[:, 1] > y)
            )
            local_tri = triangles[local]
            if not len(local_tri):
                continue
            a, b, c = local_tri.transpose(1, 0, 2)
            area = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (
                b[:, 1] - a[:, 1]
            ) * (c[:, 0] - a[:, 0])
            yy, xx = np.mgrid[y:ymax, x:xmax].reshape(2, -1) + 0.5
            sign = np.sign(area)[:, None]
            inside = np.broadcast_to(sign != 0, (len(sign), len(xx))).copy()
            for start, end in ((a, b), (b, c), (c, a)):
                edge = end - start
                cross = (
                    edge[:, 0, None] * (yy - start[:, 1, None])
                    - edge[:, 1, None] * (xx - start[:, 0, None])
                )
                inside &= cross * sign >= 0
            count += int(inside.any(axis=0).sum())
    return count
