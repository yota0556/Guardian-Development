import io, uuid, warnings
from flask import request, abort, redirect, url_for, current_app
from flask_login import current_user
from PIL import Image, ImageOps
from management import Product, db, storage, bucket, admin

MAX_IMAGE = 8 * 1024 * 1024

def upload_image(file, slug, uploaded):
    raw = file.read(MAX_IMAGE + 1)
    if len(raw) > MAX_IMAGE: abort(413)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in ('PNG', 'JPEG', 'WEBP') or image.width * image.height > 16000000:
                    abort(400, 'Unsupported image or dimensions')
                image = ImageOps.exif_transpose(image).convert('RGBA')
                image.thumbnail((2400, 2400))
                output = io.BytesIO()
                image.save(output, 'WEBP', quality=88)
    except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        abort(400, 'Invalid image')
    key = f'product-media/{slug}/{uuid.uuid4().hex}.webp'
    uploaded.append(key)
    storage().put_object(Bucket=bucket(), Key=key, Body=output.getvalue(), ContentType='image/webp')
    return key

def media_keys(data):
    return {k for k in [data.get('icon'), data.get('cover'), *[x.get('key') for x in data.get('screenshots', [])]] if k}

def cleanup(keys):
    for key in keys:
        try: storage().delete_object(Bucket=bucket(), Key=key)
        except Exception: current_app.logger.exception('Product media cleanup failed')

def update_media(data, slug, uploaded):
    for field in ('icon', 'cover'):
        if request.form.get('remove_'+field): data.pop(field, None)
        file = request.files.get(field)
        if file and file.filename: data[field] = upload_image(file, slug, uploaded)
    old = {x['key']: x for x in data.get('screenshots', [])}
    gallery = []
    for key in request.form.getlist('gallery_key'):
        if key not in old or any(x['key']==key for x in gallery): abort(400)
        if request.form.get('remove_'+key): continue
        gallery.append({'key':key,'caption':request.form.get('caption_'+key,'')[:300]})
    files = [f for f in request.files.getlist('screenshots') if f.filename]
    if len(gallery)+len(files)>12: abort(400, 'Maximum 12 screenshots')
    for file in files: gallery.append({'key':upload_image(file, slug, uploaded),'caption':''})
    data['screenshots'] = gallery
    video = request.form.get('video_url','').strip()
    if video and (not video.startswith('https://') or len(video)>2000): abort(400)
    data['video_url'] = video

@admin.get('/product-media/<slug>/<filename>')
def product_media(slug, filename):
    product = db.session.get(Product, slug)
    if not product or (not product.visible and not current_user.is_authenticated): abort(404)
    key = f'product-media/{slug}/{filename}'
    if key not in media_keys(product.data): abort(404)
    response = redirect(storage().generate_presigned_url('get_object', Params={'Bucket':bucket(),'Key':key}, ExpiresIn=300))
    response.headers['Cache-Control'] = 'private, no-store'
    return response
