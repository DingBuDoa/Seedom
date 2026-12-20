"""Run with Blender --background --python this_file -- --model ... --output ..."""
import argparse
import json
from pathlib import Path
import re
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bpy
from mathutils import Matrix, Quaternion, Vector
from blender_plugin import enable_bundled_plugin
from blender_scene_display import configure_point_cloud, configure_lighting, scene_name, add_point_handle
from blender_background import configure_background, sequence_offset
from blender_projection import camera_projection_error
from frame_spacing import export_frame_numbers


def progress(percent, text):
    print('[BLENDER_PROGRESS] ' + json.dumps(dict(percent=percent, text=text), ensure_ascii=False), flush=True)


def read_model(model):
    cameras = {}
    for line in (model / 'cameras.txt').read_text(encoding='utf-8').splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        fields = line.split()
        cameras[int(fields[0])] = (fields[1], int(fields[2]), int(fields[3]), list(map(float, fields[4:])))
    images = []
    with (model / 'images.txt').open(encoding='utf-8') as stream:
        while True:
            line = stream.readline()
            if not line:
                break
            if line.startswith('#') or not line.strip():
                continue
            fields = line.split(maxsplit=9)
            images.append({'id': int(fields[0]), 'q': list(map(float, fields[1:5])),
                           't': list(map(float, fields[5:8])), 'camera': int(fields[8]), 'name': fields[9].strip()})
            stream.readline()  # The second line contains the image's 2D observations.
    return cameras, images


def copy_scene_render_settings(source, target):
    """Copy scalar render settings from Blender's startup scene.

    ``bpy.data.scenes.new`` uses Blender's internal defaults, which can differ
    from the user's New Project scene (notably Cycles samples and device). Keep
    those preferences in the generated file while leaving collections and
    objects isolated from the user's startup scene.
    """
    for owner_name in ('render', 'cycles', 'view_settings'):
        source_owner = getattr(source, owner_name, None)
        target_owner = getattr(target, owner_name, None)
        if source_owner is None or target_owner is None:
            continue
        for prop in source_owner.bl_rna.properties:
            identifier = prop.identifier
            # This is a transient viewport state; setting it from background
            # mode calls Blender's UI redraw callback with no context area.
            if identifier in {'rna_type', 'preview_pause'} or prop.is_readonly:
                continue
            try:
                value = getattr(source_owner, identifier)
                if isinstance(value, (bool, int, float, str)):
                    setattr(target_owner, identifier, value)
            except (AttributeError, TypeError, ValueError, RuntimeError):
                # Blender versions expose slightly different render settings.
                continue


def intrinsics(camera):
    kind, width, height, parameters = camera
    if kind in ('SIMPLE_PINHOLE', 'SIMPLE_RADIAL', 'RADIAL', 'SIMPLE_RADIAL_FISHEYE', 'RADIAL_FISHEYE'):
        f, cx, cy = parameters[:3]
        return width, height, f, f, cx, cy
    if kind in ('PINHOLE', 'OPENCV', 'OPENCV_FISHEYE', 'FULL_OPENCV', 'FOV', 'THIN_PRISM_FISHEYE'):
        fx, fy, cx, cy = parameters[:4]
        return width, height, fx, fy, cx, cy
    raise ValueError('Unsupported camera model: ' + kind)


def import_model(model, output, fps, as_mesh=True, suppress_warnings=True,
                 background_images=True, point_radius=0.005, draw_points=True,
                 images_directory=None, report_path=None, frame_start_offset=0,
                 allow_empty_points=False, background_map=None):
    if type(frame_start_offset) is not int or not 0 <= frame_start_offset <= 10000:
        raise ValueError('导出起始帧偏移需要是 0 到 10000 之间的整数')
    if not allow_empty_points and not as_mesh and not draw_points:
        raise ValueError('Enable colored point display or mesh export')
    progress(2, '正在加载摄影测量导入组件…')
    plugin = enable_bundled_plugin()
    progress(5, '正在读取相机数据…')
    cameras, images = read_model(model)
    if not images:
        raise ValueError('Model has no registered cameras')
    # Preserve this Blender installation's preferences, but build a fresh scene.
    old_scenes = list(bpy.data.scenes)
    template_scene = bpy.context.scene or (old_scenes[0] if old_scenes else None)
    scene = bpy.data.scenes.new(scene_name('Camera Reconstruction', '相机重建'))
    if template_scene is not None:
        copy_scene_render_settings(template_scene, scene)
    bpy.context.window.scene = scene
    for old_scene in old_scenes: bpy.data.scenes.remove(old_scene)
    for obj in list(scene.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    images_directory = images_directory or next((candidate for parent in model.parents
        for candidate in (parent / '_cache/images', parent / 'images') if candidate.is_dir()), None)
    if background_images and images_directory is None:
        raise ValueError('Missing images folder for camera background. Disable background images or restore the project images folder.')
    existing_collections = set(bpy.data.collections)
    cloud = None
    if allow_empty_points:
        # Pure rotation has no valid depth. Keep a usable camera track while
        # avoiding an importer call that expects at least one point.
        collection = bpy.data.collections.new(scene_name('AutoTracker Reconstruction', '相机旋转轨迹'))
        scene.collection.children.link(collection)
        count = 0
        progress(10, '仅旋转模式：跳过点云，正在生成相机动画…')
    else:
        # Call the supplied addon's actual COLMAP operator. Its misspelled
        # property add_points_as_mesh_oject is part of its public RNA interface.
        progress(10, '正在读取点云及颜色…')
        imported = bpy.ops.import_scene.colmap_model('EXEC_DEFAULT', directory=str(model) + '/',
            image_dp=str(images_directory or model), image_fp_type='RELATIVE',
            use_workspace_images=False, import_cameras=False, add_camera_motion_as_animation=False,
            add_background_images=False, add_animated_camera_background_images=False,
            import_points=True, draw_points_with_gpu=False,
            add_points_to_point_cloud_handle=False, add_points_as_mesh_oject=True,
            add_mesh_to_point_geometry_nodes=False, point_radius=point_radius,
            point_subdivisions=1, add_color_as_custom_property=False,
            center_points=False, point_cloud_display_sparsity=1,
            suppress_distortion_warnings=suppress_warnings, adjust_clipping_distance=False)
        if imported != {'FINISHED'}:
            raise RuntimeError('Photogrammetry Importer did not finish')
        collection = next((c for c in bpy.data.collections if c not in existing_collections), None)
        if collection is None:
            raise RuntimeError('Photogrammetry Importer created no reconstruction')
        collection.name = scene_name('AutoTracker Reconstruction', '相机与点云重建')
        cloud = next(obj for obj in collection.all_objects if obj.type == 'MESH')
        count = len(cloud.data.vertices)
        if not count:
            raise ValueError('Model has no points')
        cloud['point_count'] = count
        cloud['description'] = 'Imported with bundled Photogrammetry Importer'
        cloud.name = scene_name('Mesh Point Cloud', '网格点云（Mesh Point Cloud）')
        progress(25, f'已读取 {count:,} 个点，正在生成相机动画…')

    camera_data = bpy.data.cameras.new(scene_name('Tracked Camera', '跟踪相机'))
    camera = bpy.data.objects.new(camera_data.name, camera_data)
    collection.objects.link(camera)
    scene.camera = camera
    camera.rotation_mode = 'QUATERNION'
    camera_data.sensor_fit = 'HORIZONTAL'
    camera_data.sensor_width = 36
    camera_data.clip_start = 0.001
    camera_data.clip_end = 100000
    camera_data.display_size = 0.25
    conversion = Matrix.Diagonal((1, -1, -1, 1))
    previous = None
    frames = []
    projection_errors = []
    all_ordered_images = sorted(images, key=lambda item: [int(part) if part.isdigit() else part.casefold()
                               for part in re.split(r'(\d+)', item['name'])])
    vggt_report_path = model / 'vggt-report.json'
    vggt_report = json.loads(vggt_report_path.read_text(encoding='utf-8')) if vggt_report_path.is_file() else {}
    focal_context_consensus = vggt_report.get('focal_context_consensus')
    # Blender's render pixel aspect cannot be animated. Preserve the original
    # per-frame intrinsics on the scene, use a robust fixed aspect for rendering,
    # and report the approximation separately from coordinate-conversion error.
    fixed_aspect = statistics.median(intrinsics(cameras[image['camera']])[2] /
                                     intrinsics(cameras[image['camera']])[3]
                                     for image in all_ordered_images)
    scene.render.pixel_aspect_x = max(1., 1 / fixed_aspect)
    scene.render.pixel_aspect_y = max(1., fixed_aspect)
    aspect_approximation_px = 0.
    source_frame_numbers = []
    for sequence, image in enumerate(all_ordered_images, 1):
        match = re.search(r'(\d+)$', Path(image['name']).stem)
        source_frame_numbers.append(int(match.group(1)) if match else sequence)
    if len(set(source_frame_numbers)) != len(source_frame_numbers):
        raise ValueError('Image names produce duplicate animation frame numbers')
    frame_numbers = export_frame_numbers(len(all_ordered_images), frame_start_offset)
    source_frame_duration = max(source_frame_numbers) - min(source_frame_numbers) + 1
    if background_images:
        first = all_ordered_images[0]
        mapping = json.loads(background_map.read_text(encoding='utf-8'))['images'] if background_map else {}
        image_path = images_directory / mapping.get(first['name'], first['name'])
        if not image_path.is_file():
            raise FileNotFoundError(f'Missing camera background: {image_path}')
        background = camera_data.background_images.new()
        background.image = bpy.data.images.load(str(image_path), check_existing=True)
        background.image.source = 'SEQUENCE'
        background.image_user.frame_start = frame_numbers[0]
        background.image_user.frame_offset = sequence_offset(background.image)
        background.image_user.frame_duration = source_frame_duration
        background.image_user.use_auto_refresh = True
        background.display_depth = 'BACK'
        background.alpha = 0.7
        camera_data.show_background_images = True
    for sequence, image in enumerate(all_ordered_images, 1):
        frame = frame_numbers[sequence - 1]
        # Evaluate at the frame being written. A view-layer update at frame 1
        # otherwise restores frame 1's already-keyed intrinsics mid-import.
        scene.frame_set(frame)
        frames.append(frame)
        width, height, fx, fy, cx, cy = intrinsics(cameras[image['camera']])
        scene.render.resolution_x, scene.render.resolution_y = width, height
        scene.render.resolution_percentage = 100
        effective_fy = fx / fixed_aspect
        aspect_approximation_px = max(aspect_approximation_px,
            max(abs(height * .1 - cy), abs(height * .9 - cy)) * abs(effective_fy / fy - 1))
        pose = Quaternion(image['q']).to_matrix().to_4x4()
        pose.translation = Vector(image['t'])
        camera.matrix_world = pose.inverted() @ conversion
        quaternion = camera.rotation_quaternion.copy()
        if previous is not None and previous.dot(quaternion) < 0:
            quaternion.negate()
            camera.rotation_quaternion = quaternion
        previous = quaternion
        camera_data.lens = fx * 36 / width
        camera_data.shift_x = (width / 2 - cx) / width
        camera_data.shift_y = (cy - height / 2) * fixed_aspect / width
        camera.keyframe_insert(data_path='location', frame=frame)
        camera.keyframe_insert(data_path='rotation_quaternion', frame=frame)
        for property_name in ('lens', 'shift_x', 'shift_y'):
            camera_data.keyframe_insert(data_path=property_name, frame=frame)
        # Check a stable grid of in-frame rays instead of arbitrary cloud points.
        if sequence in (1, len(all_ordered_images) // 2, len(all_ordered_images)):
            bpy.context.view_layer.update()
            projection_errors.append(camera_projection_error(scene, camera, pose,
                                     (width, height, fx, effective_fy, cx, cy)))
        if sequence == 1 or sequence % max(1, len(all_ordered_images) // 20) == 0 or sequence == len(all_ordered_images):
            progress(25 + int(50 * sequence / len(all_ordered_images)), f'正在生成相机动画：{sequence}/{len(all_ordered_images)} 帧')

    # Blender 4.4+ uses layered actions; older versions expose legacy fcurves.
    for owner in (camera, camera_data):
        action = owner.animation_data.action
        if hasattr(action, 'fcurves'):
            curves = action.fcurves
        else:
            curves = [curve for layer in action.layers for strip in layer.strips
                      for bag in strip.channelbags for curve in bag.fcurves]
        for curve in curves:
            for key in curve.keyframe_points:
                key.interpolation = 'LINEAR'
    scene.render.fps = max(1, round(fps))
    scene.render.fps_base = scene.render.fps / fps
    scene.frame_start, scene.frame_end = min(frames), max(frames)
    scene.frame_set(scene.frame_start)
    scene['source_model'] = str(model)
    scene['camera_parameters'] = json.dumps(cameras)
    scene['fixed_pixel_aspect'] = fixed_aspect
    scene['pixel_aspect_approximation_px'] = aspect_approximation_px
    if aspect_approximation_px > .1:
        print(f'[BLENDER_PROJECTION_NOTE] Blender uses a fixed pixel aspect; '
              f'per-frame aspect approximation up to {aspect_approximation_px:.4f}px '
              'on validation rays. Original intrinsics are preserved in camera_parameters.', flush=True)
    scene['registered_frames'] = len(all_ordered_images)
    scene['source_registered_frames'] = len(images)
    scene['frame_start_offset'] = frame_start_offset
    scene['photogrammetry_importer_version'] = str(plugin.bl_info['version'])
    scene['points_as_mesh'] = as_mesh
    scene['rotation_only'] = bool(allow_empty_points)
    scene['suppress_distortion_warnings'] = suppress_warnings
    scene['lens_distortion_note'] = 'Camera animation uses ideal pinhole projection; lens distortion is not applied. COLMAP parameters are stored on scene.'
    scene['scale_note'] = 'Monocular SfM has arbitrary global scale and orientation.'
    maximum_error = max(projection_errors, default=0)
    print('[BLENDER_PROJECTION] ' + json.dumps(dict(
        method='in-frame-reference-rays-v1', max_error_px=maximum_error,
        tolerance_px=0.1, checked_frames=len(projection_errors))), flush=True)
    if maximum_error > 0.1:
        raise ValueError(f'Blender/COLMAP ideal projection mismatch: {maximum_error:.6f}px')
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    # Build the expensive display graph only after camera keyframes are complete.
    progress(80, '正在保存点云对象、颜色与显示设置…' if cloud is not None else '正在保存相机旋转轨迹…')
    if cloud is not None:
        configure_point_cloud(cloud, point_radius, render_mesh=as_mesh)
        if draw_points: add_point_handle(cloud, point_radius)
    configure_lighting(scene)
    if background_images:
        progress(87, '正在配置预览与渲染背景合成…')
        configure_background(scene, background.image, frame_numbers[0], source_frame_duration)
        try:
            background.image.filepath = bpy.path.relpath(str(image_path), start=str(output.parent))
        except ValueError:  # Exporting to another Windows drive needs an absolute path.
            background.image.filepath = str(image_path)
    scene['native_point_display'] = int(cloud is not None)
    scene['export_language'] = bpy.context.preferences.view.language
    scene['draw_colored_points'] = draw_points
    progress(92, '正在写入 Blender 工程文件…')
    bpy.ops.wm.save_as_mainfile(filepath=str(output))
    report = {'blend': str(output), 'registered_frames': len(all_ordered_images), 'points': count,
              'frame_start': scene.frame_start, 'frame_end': scene.frame_end, 'fps': fps,
              'camera_focal_context_consensus': focal_context_consensus,
              'max_ideal_projection_difference_px': maximum_error,
              'pixel_aspect_approximation_px': aspect_approximation_px,
              'ideal_projection_validation': 'in-frame-reference-rays-v1',
              'lens_distortion_applied': False, 'as_mesh': as_mesh,
              'suppress_distortion_warnings': suppress_warnings,
              'background_images': background_images, 'point_radius': point_radius,
              'frame_start_offset': frame_start_offset, 'source_registered_frames': len(images),
              'render_background': background_images,
              'draw_points': draw_points,
              'native_point_display': cloud is not None, 'viewport_shading': 'MATERIAL',
              'language': bpy.context.preferences.view.language,
              'importer': 'bundled photogrammetry_importer', 'importer_version': list(plugin.bl_info['version']),
              'blender_version': bpy.app.version_string, 'blender_binary': bpy.app.binary_path}
    (report_path or output.with_suffix('.import.json')).write_text(json.dumps(report, indent=2), encoding='utf-8')
    print('[BLENDER_IMPORT_PASS] ' + json.dumps(report), flush=True)
    progress(99, '工程已保存，正在结束 Blender 后台进程…')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--fps', type=float, default=30)
    parser.add_argument('--as-mesh', type=int, choices=(0, 1), default=1)
    parser.add_argument('--suppress-distortion-warnings', type=int, choices=(0, 1), default=1)
    parser.add_argument('--background-images', type=int, choices=(0, 1), default=1)
    parser.add_argument('--point-radius', type=float, default=0.005)
    parser.add_argument('--draw-points', type=int, choices=(0, 1), default=1)
    parser.add_argument('--images', type=Path)
    parser.add_argument('--report', type=Path)
    parser.add_argument('--frame-start-offset', type=int, default=0)
    parser.add_argument('--allow-empty-points', action='store_true')
    parser.add_argument('--background-map', type=Path)
    arguments = parser.parse_args(sys.argv[sys.argv.index('--') + 1:])
    if not 0 < arguments.fps <= 240 or not 0 < arguments.point_radius <= 100:
        raise ValueError('FPS or point radius is outside the allowed range')
    import_model(arguments.model.resolve(), arguments.output.resolve(), arguments.fps,
                 bool(arguments.as_mesh), bool(arguments.suppress_distortion_warnings),
                 bool(arguments.background_images), arguments.point_radius, bool(arguments.draw_points),
                 arguments.images, arguments.report, arguments.frame_start_offset,
                 arguments.allow_empty_points, arguments.background_map)
