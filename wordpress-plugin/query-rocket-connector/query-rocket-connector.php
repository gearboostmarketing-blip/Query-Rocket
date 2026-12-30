<?php
/**
 * Plugin Name: Query Rocket Connector
 * Description: Lets the GearBoost Query Rocket hub crawl this site from inside the server, apply approved SEO fixes through Rank Math or Yoast, verify them, and roll them back. Optionally measures visits and leads first-party (Data Rocket).
 * Version: 1.9.0
 * Author: GearBoost Marketing
 * Requires PHP: 7.4
 * Requires at least: 6.0
 * Update URI: https://github.com/gearboostmarketing-blip/Query-Rocket
 */

if (!defined('ABSPATH')) {
    exit;
}

define('QR_VERSION', '1.9.0');
define('QR_NS', 'query-rocket/v1');

register_activation_hook(__FILE__, 'qr_activate');

add_action('plugins_loaded', function () {
    if (get_option('qr_db_version') !== QR_VERSION) {
        qr_activate();
    }
});

function qr_activate() {
    global $wpdb;
    $table = $wpdb->prefix . 'qr_changes';
    $charset = $wpdb->get_charset_collate();
    require_once ABSPATH . 'wp-admin/includes/upgrade.php';
    dbDelta("CREATE TABLE $table (
        id bigint(20) unsigned NOT NULL AUTO_INCREMENT,
        fix_id varchar(40) NOT NULL DEFAULT '',
        object_ref varchar(60) NOT NULL DEFAULT '',
        kind varchar(40) NOT NULL DEFAULT '',
        target text NULL,
        old_value longtext NULL,
        new_value longtext NULL,
        created_at datetime NOT NULL,
        rolled_back tinyint(1) NOT NULL DEFAULT 0,
        PRIMARY KEY  (id),
        KEY fix_id (fix_id)
    ) $charset;");
    if (!get_option('qr_secret')) {
        update_option('qr_secret', wp_generate_password(48, false, false), false);
    }
    update_option('qr_db_version', QR_VERSION, false);
}

/* ------------------------------------------------------------------ auth */

function qr_verify_request(WP_REST_Request $request) {
    $secret = get_option('qr_secret');
    $ts = $request->get_header('x-qr-timestamp');
    $sig = $request->get_header('x-qr-signature');
    if (!$secret || !$ts || !$sig) {
        return new WP_Error('qr_unauthorized', 'Missing signature.', array('status' => 401));
    }
    if (abs(time() - intval($ts)) > 300) {
        return new WP_Error('qr_clock', 'Request expired. Check the server clocks.', array('status' => 401));
    }
    $payload = $ts . "\n" . strtoupper($request->get_method()) . "\n" . $request->get_route() . "\n" . hash('sha256', $request->get_body());
    $expected = hash_hmac('sha256', $payload, $secret);
    if (!hash_equals($expected, $sig)) {
        return new WP_Error('qr_unauthorized', 'Bad signature.', array('status' => 401));
    }
    return true;
}

/* ------------------------------------------------------------------ updates */

/**
 * New versions come from the Query Rocket hub and appear on the normal Plugins and Updates screens.
 * The hub tells the plugin its address once, in a signed request. After that the address is locked:
 * only "Create a new key" in WordPress clears it, so a leaked key can't point updates somewhere else.
 */
function qr_update_hub() {
    return (string) get_option('qr_update_hub', '');
}

function qr_rest_updates(WP_REST_Request $request) {
    $p = $request->get_json_params();
    $hub = isset($p['hub']) && is_string($p['hub']) ? untrailingslashit(esc_url_raw($p['hub'], array('https'))) : '';
    if (!preg_match('#^https://[a-z0-9.-]+$#i', $hub)) {
        return new WP_Error('qr_hub', 'The hub address must be a plain https address.', array('status' => 400));
    }
    $now = qr_update_hub();
    if ($now && $now !== $hub) {
        return new WP_Error('qr_hub_locked', 'Updates already come from ' . $now . '. To change that, create a new key in WordPress under Settings, Query Rocket.', array('status' => 409));
    }
    if (!$now) {
        update_option('qr_update_hub', $hub, false);
        delete_site_transient('update_plugins');
    }
    return array('ok' => true, 'update_hub' => $hub);
}

/** What the hub offers: version, package address, sha256. Null when it can't be read or doesn't look right. */
function qr_update_info() {
    static $info = false;
    $hub = qr_update_hub();
    if (!$hub) {
        return null;
    }
    if ($info !== false) {
        return $info;
    }
    $info = null;
    $r = wp_remote_get($hub . '/connector/update.json', array('timeout' => 10));
    if (is_wp_error($r) || wp_remote_retrieve_response_code($r) !== 200) {
        return $info;
    }
    $d = json_decode(wp_remote_retrieve_body($r), true);
    if (!is_array($d) || empty($d['version']) || empty($d['package']) || empty($d['sha256'])
        || !preg_match('/^\d+\.\d+\.\d+$/', (string) $d['version'])
        || !preg_match('/^[a-f0-9]{64}$/', (string) $d['sha256'])
        || strpos((string) $d['package'], $hub . '/') !== 0) {
        return $info;
    }
    $info = $d;
    return $info;
}

add_filter('update_plugins_github.com', function ($update, $data, $file) {
    if ($file !== plugin_basename(__FILE__)) {
        return $update;
    }
    $d = qr_update_info();
    if (!$d) {
        return $update;
    }
    return array(
        'slug' => 'query-rocket-connector', 'version' => $d['version'], 'url' => qr_update_hub(), 'package' => $d['package'],
        'sha256' => $d['sha256'], 'requires' => isset($d['requires']) ? $d['requires'] : '',
        'requires_php' => isset($d['requires_php']) ? $d['requires_php'] : '', 'tested' => isset($d['tested']) ? $d['tested'] : '',
    );
}, 10, 3);

/** "View details" on the Plugins screen. */
add_filter('plugins_api', function ($result, $action, $args) {
    if ($action !== 'plugin_information' || empty($args->slug) || $args->slug !== 'query-rocket-connector') {
        return $result;
    }
    $d = qr_update_info();
    if (!$d) {
        return new WP_Error('qr_update', 'Query Rocket could not be reached. Try again in a few minutes.');
    }
    $notes = isset($d['notes']) && is_array($d['notes']) ? $d['notes'] : array();
    return (object) array(
        'name' => 'Query Rocket Connector', 'slug' => 'query-rocket-connector', 'version' => $d['version'],
        'author' => 'GearBoost Marketing', 'requires' => isset($d['requires']) ? $d['requires'] : '',
        'requires_php' => isset($d['requires_php']) ? $d['requires_php'] : '', 'download_link' => $d['package'],
        'sections' => array('changelog' => '<ul><li>' . implode('</li><li>', array_map('esc_html', $notes)) . '</li></ul>'),
    );
}, 10, 3);

/** Install only the exact file the hub described: a cut-off or swapped download is refused and the old version stays. */
add_filter('upgrader_pre_download', function ($reply, $package) {
    $hub = qr_update_hub();
    if ($reply !== false || !$hub || !is_string($package) || strpos($package, $hub . '/connector/') !== 0) {
        return $reply;
    }
    $all = get_site_transient('update_plugins');
    $file = plugin_basename(__FILE__);
    $want = is_object($all) && isset($all->response[$file]->sha256) ? $all->response[$file]->sha256 : '';
    if (!$want) {
        $d = qr_update_info();
        $want = $d ? $d['sha256'] : '';
    }
    $tmp = download_url($package, 120);
    if (is_wp_error($tmp)) {
        return $tmp;
    }
    if (!$want || !hash_equals($want, hash_file('sha256', $tmp))) {
        wp_delete_file($tmp);
        return new WP_Error('qr_update', 'The download did not match what Query Rocket published, so nothing was changed. Press "Check again" on the Updates screen and retry.');
    }
    return $tmp;
}, 10, 2);

/* ------------------------------------------------------------------ SEO plugin fields */

function qr_seo_plugin() {
    if (defined('RANK_MATH_VERSION') || class_exists('RankMath')) {
        return 'rankmath';
    }
    if (defined('WPSEO_VERSION')) {
        return 'yoast';
    }
    return 'none';
}

function qr_keys($field) {
    $map = array(
        'rankmath' => array('title' => 'rank_math_title', 'description' => 'rank_math_description', 'focus' => 'rank_math_focus_keyword', 'canonical' => 'rank_math_canonical_url'),
        'yoast'    => array('title' => '_yoast_wpseo_title', 'description' => '_yoast_wpseo_metadesc', 'focus' => '_yoast_wpseo_focuskw', 'canonical' => '_yoast_wpseo_canonical'),
        'none'     => array('title' => '_qr_title', 'description' => '_qr_description', 'focus' => '_qr_focus_keyword', 'canonical' => '_qr_canonical'),
    );
    return $map[qr_seo_plugin()][$field];
}

function qr_front_option() {
    $p = qr_seo_plugin();
    if ($p === 'rankmath') {
        return array('rank-math-options-titles', array('title' => 'homepage_title', 'description' => 'homepage_description'));
    }
    if ($p === 'yoast') {
        return array('wpseo_titles', array('title' => 'title-home-wpseo', 'description' => 'metadesc-home-wpseo'));
    }
    return array('qr_front_fields', array('title' => 'title', 'description' => 'description', 'focus' => 'focus'));
}

/** Map a public URL to "post:ID", "term:ID", or "front:posts". */
function qr_resolve($url) {
    $url = strtok($url, '?#');
    if (untrailingslashit($url) === untrailingslashit(home_url('/'))) {
        if (get_option('show_on_front') === 'page' && get_option('page_on_front')) {
            return 'post:' . intval(get_option('page_on_front'));
        }
        return 'front:posts';
    }
    $id = url_to_postid($url);
    if ($id) {
        return 'post:' . $id;
    }
    $path = trim(wp_parse_url($url, PHP_URL_PATH), '/');
    $slug = basename($path);
    foreach (get_taxonomies(array('public' => true)) as $tax) {
        $term = get_term_by('slug', $slug, $tax);
        if ($term && !is_wp_error($term) && untrailingslashit(get_term_link($term)) === untrailingslashit($url)) {
            return 'term:' . $term->term_id;
        }
    }
    return '';
}

function qr_get_field($ref, $field) {
    list($type, $id) = array_pad(explode(':', $ref, 2), 2, '');
    if ($type === 'post') {
        return (string) get_post_meta(intval($id), qr_keys($field), true);
    }
    if ($type === 'term') {
        return (string) get_term_meta(intval($id), qr_keys($field), true);
    }
    list($opt, $keys) = qr_front_option();
    $o = get_option($opt, array());
    return isset($keys[$field], $o[$keys[$field]]) ? (string) $o[$keys[$field]] : '';
}

function qr_set_field($ref, $field, $value) {
    list($type, $id) = array_pad(explode(':', $ref, 2), 2, '');
    if ($type === 'post') {
        update_post_meta(intval($id), qr_keys($field), wp_slash($value));
        return true;
    }
    if ($type === 'term') {
        if (qr_seo_plugin() === 'yoast') {
            return new WP_Error('qr_unsupported', 'Yoast term fields are not supported yet.', array('status' => 422));
        }
        update_term_meta(intval($id), qr_keys($field), wp_slash($value));
        return true;
    }
    list($opt, $keys) = qr_front_option();
    if (!isset($keys[$field])) {
        return new WP_Error('qr_unsupported', 'That field can\'t be set on a blog-posts homepage.', array('status' => 422));
    }
    $o = get_option($opt, array());
    $o[$keys[$field]] = $value;
    update_option($opt, $o);
    return true;
}

function qr_modified($ref) {
    list($type, $id) = array_pad(explode(':', $ref, 2), 2, '');
    if ($type === 'post') {
        $p = get_post(intval($id));
        return $p ? $p->post_modified_gmt : '';
    }
    return '';
}

/* ------------------------------------------------------------------ change log */

function qr_log($fix_id, $ref, $kind, $target, $old, $new) {
    global $wpdb;
    $wpdb->insert($wpdb->prefix . 'qr_changes', array(
        'fix_id' => (string) $fix_id, 'object_ref' => $ref, 'kind' => $kind, 'target' => $target,
        'old_value' => maybe_serialize($old), 'new_value' => maybe_serialize($new), 'created_at' => current_time('mysql', true),
    ));
    return (int) $wpdb->insert_id;
}

function qr_existing_change($fix_id) {
    global $wpdb;
    return $wpdb->get_row($wpdb->prepare(
        "SELECT * FROM {$wpdb->prefix}qr_changes WHERE fix_id = %s AND rolled_back = 0 ORDER BY (kind = 'builder'), id DESC LIMIT 1", (string) $fix_id));
}

function qr_purge($ref) {
    list($type, $id) = array_pad(explode(':', $ref, 2), 2, '');
    if ($type === 'post') {
        clean_post_cache(intval($id));
        if (function_exists('rocket_clean_post')) {
            rocket_clean_post(intval($id));
        }
        do_action('litespeed_purge_post', intval($id));
    }
    do_action('breeze_clear_all_cache');   // Cloudways (Breeze + Varnish)
    if (function_exists('w3tc_flush_all')) {
        w3tc_flush_all();
    }
    if (function_exists('wp_cache_clear_cache')) {
        wp_cache_clear_cache();
    }
}

/* ------------------------------------------------------------------ images */

function qr_normalize_src($src) {
    $src = strtok($src, '?#');
    return preg_replace('/-\d+x\d+(?=\.[a-z0-9]+$)/i', '', $src);
}

function qr_alt_overrides() {
    $o = get_option('qr_alt_overrides', array());
    return is_array($o) ? $o : array();
}

function qr_apply_alt($src, $alt) {
    $key = qr_normalize_src($src);
    $overrides = qr_alt_overrides();
    $old = isset($overrides[$key]) ? $overrides[$key] : '';
    $attachment = attachment_url_to_postid($key);
    if ($attachment) {
        $old = (string) get_post_meta($attachment, '_wp_attachment_image_alt', true);
        update_post_meta($attachment, '_wp_attachment_image_alt', $alt);
    }
    if ($alt === '') {
        unset($overrides[$key]);
    } else {
        $overrides[$key] = $alt;
    }
    update_option('qr_alt_overrides', $overrides, true);
    return $old;
}

/** Fill empty alt attributes in rendered content from the override map. */
function qr_fill_alts($html) {
    $overrides = qr_alt_overrides();
    if (!$overrides || stripos($html, '<img') === false) {
        return $html;
    }
    return preg_replace_callback('/<img\b[^>]*>/i', function ($m) use ($overrides) {
        $tag = $m[0];
        if (!preg_match('/\ssrc=["\']([^"\']+)["\']/i', $tag, $s)) {
            return $tag;
        }
        $key = qr_normalize_src(html_entity_decode($s[1]));
        if (!isset($overrides[$key])) {
            return $tag;
        }
        // Escaped for preg_replace too, or the "$25" in "$25 off" is read as a placeholder and vanishes.
        $alt = addcslashes(esc_attr($overrides[$key]), '\\$');
        if (preg_match('/\salt=(["\'])\s*\1/i', $tag)) {
            return preg_replace('/\salt=(["\'])\s*\1/i', ' alt="' . $alt . '"', $tag, 1);
        }
        if (!preg_match('/\salt=/i', $tag)) {
            return preg_replace('/^<img\b/i', '<img alt="' . $alt . '"', $tag, 1);
        }
        return $tag;
    }, $html);
}
add_filter('the_content', 'qr_fill_alts', 99);
add_filter('post_thumbnail_html', 'qr_fill_alts', 99);
add_filter('wp_get_attachment_image_attributes', function ($attr) {
    if (empty($attr['alt']) && !empty($attr['src'])) {
        $o = qr_alt_overrides();
        $k = qr_normalize_src($attr['src']);
        if (isset($o[$k])) {
            $attr['alt'] = $o[$k];
        }
    }
    return $attr;
}, 99);

/* ------------------------------------------------------------------ schema + no-SEO-plugin output */

add_action('wp_head', function () {
    $ref = '';
    if (is_front_page() && !is_page()) {
        $ref = 'front:posts';
        $json = get_option('qr_front_schema', '');
    } elseif (is_singular()) {
        $json = get_post_meta(get_queried_object_id(), '_qr_schema', true);
    } else {
        $json = '';
    }
    if ($json && json_decode($json) !== null) {
        echo "\n<script type=\"application/ld+json\" class=\"query-rocket-schema\">" . wp_json_encode(json_decode($json)) . "</script>\n";
    }
    if (qr_seo_plugin() === 'none' && is_singular()) {
        $d = get_post_meta(get_queried_object_id(), '_qr_description', true);
        if ($d) {
            echo '<meta name="description" content="' . esc_attr($d) . "\">\n";
        }
    }
}, 20);

add_filter('pre_get_document_title', function ($title) {
    if (qr_seo_plugin() === 'none' && is_singular()) {
        $t = get_post_meta(get_queried_object_id(), '_qr_title', true);
        if ($t) {
            return $t;
        }
    }
    return $title;
}, 99);

function qr_get_schema($ref) {
    list($type, $id) = array_pad(explode(':', $ref, 2), 2, '');
    return $type === 'post' ? (string) get_post_meta(intval($id), '_qr_schema', true) : (string) get_option('qr_front_schema', '');
}

function qr_set_schema($ref, $json) {
    list($type, $id) = array_pad(explode(':', $ref, 2), 2, '');
    if ($type === 'post') {
        $json === '' ? delete_post_meta(intval($id), '_qr_schema') : update_post_meta(intval($id), '_qr_schema', wp_slash($json));
    } elseif ($type === 'front') {
        update_option('qr_front_schema', $json, true);
    } else {
        return new WP_Error('qr_unsupported', 'Schema can only be added to posts, pages, and the homepage.', array('status' => 422));
    }
    return true;
}

/* ------------------------------------------------------------------ links */

/**
 * Save a post's content exactly as given. The hub's requests carry a signature, not a logged-in user, and for those
 * WordPress strips maps, videos, forms and scripts from the whole page on save. We only ever change one link, so the
 * rest must go back untouched.
 */
function qr_save_content($post_id, $content) {
    $filtered = has_filter('content_save_pre', 'wp_filter_post_kses') !== false;
    if ($filtered) {
        kses_remove_filters();
    }
    $r = wp_update_post(array('ID' => $post_id, 'post_content' => wp_slash($content)), true);
    if ($filtered) {
        kses_init_filters();
    }
    return $r;
}

/** Swap (or remove) a link in some content. Returns array(new content, how many changed). */
function qr_swap_link($content, $old_url, $new_url) {
    $path = wp_parse_url($old_url, PHP_URL_PATH);
    $candidates = array_unique(array_filter(array($old_url, untrailingslashit($old_url), $path, untrailingslashit((string) $path))));
    $count = 0;
    foreach ($candidates as $c) {
        $q = preg_quote($c, '/');
        if ($new_url === 'REMOVE') {
            $content = preg_replace('/<a\b[^>]*\shref=(["\'])' . $q . '\/?\1[^>]*>(.*?)<\/a>/is', '$2', $content, -1, $n);
        } else {
            $content = preg_replace('/(\shref=)(["\'])' . $q . '\/?\2/i', '$1$2' . str_replace('$', '\$', esc_url($new_url)) . '$2', $content, -1, $n);
        }
        $count += $n;
    }
    return array($content, $count);
}

function qr_replace_link($post_id, $old_url, $new_url) {
    $post = get_post($post_id);
    if (!$post) {
        return new WP_Error('qr_missing', 'Post not found.', array('status' => 404));
    }
    list($content, $count) = qr_swap_link($post->post_content, $old_url, $new_url);
    if (!$count) {
        return new WP_Error('qr_not_found', 'The link isn\'t in this page\'s editable content. It may be in a menu, footer, widget, or page builder data.', array('status' => 422));
    }
    $old = $post->post_content;
    $r = qr_save_content($post_id, $content);
    return is_wp_error($r) ? $r : $old;
}


/* ------------------------------------------------------------------ internal links (1.3) */

/**
 * Turn the first plain-text occurrence of $phrase in a post's content into a link to $url.
 * Never inside an existing link, a heading, a script/style block, an HTML comment or a shortcode,
 * and the words themselves are never changed. Returns the old content (for rollback) or a WP_Error.
 */
function qr_insert_link($post_id, $phrase, $url) {
    $post = get_post($post_id);
    if (!$post) {
        return new WP_Error('qr_missing', 'Post not found.', array('status' => 404));
    }
    if (trim($phrase) === '' || strlen($phrase) > 120) {
        return new WP_Error('qr_bad_phrase', 'That link text is empty or too long.', array('status' => 422));
    }
    $new = qr_link_phrase($post->post_content, $phrase, $url);
    if ($new === null) {
        $hint = qr_builder_data($post_id) ? ' This page is built with Oxygen, so its text lives in the builder data. Add the link in Oxygen.' : '';
        return new WP_Error('qr_not_found', 'Those words aren\'t in this page\'s editable text (outside links and headings).' . $hint, array('status' => 422));
    }
    $old = $post->post_content;
    $r = qr_save_content($post_id, $new);
    return is_wp_error($r) ? $r : $old;
}

/** The content with the first plain occurrence of $phrase linked, or null when it isn't there. */
function qr_link_phrase($content, $phrase, $url) {
    $words = preg_split('/\s+/', trim($phrase));
    $pattern = '/(?<![\p{L}\p{N}])' . implode('(?:\s|&nbsp;)+', array_map(function ($w) { return preg_quote($w, '/'); }, $words)) . '(?![\p{L}\p{N}])/iu';
    $parts = preg_split('/(<!--.*?-->|<[^>]+>)/s', $content, -1, PREG_SPLIT_DELIM_CAPTURE);
    $parts = is_array($parts) ? $parts : array();
    $block = 0;   // inside <a>, <h1-6>, <script>, <style>, <button>, <code>
    $done = false;
    foreach ($parts as $i => $part) {
        if ($part === '') {
            continue;
        }
        if ($part[0] === '<') {
            if (preg_match('#^<(a|h[1-6]|script|style|button|code|pre|figcaption)\b#i', $part)) {
                $block++;
            } elseif (preg_match('#^</(a|h[1-6]|script|style|button|code|pre|figcaption)\s*>#i', $part)) {
                $block = max(0, $block - 1);
            }
            continue;
        }
        if ($done || $block > 0) {
            continue;
        }
        if (!preg_match($pattern, $part, $m, PREG_OFFSET_CAPTURE)) {
            continue;
        }
        $pos = $m[0][1];
        $before = substr($part, 0, $pos);
        if (strrpos($before, '[') !== false && strrpos($before, '[') > (int) strrpos($before, ']')) {
            continue;   // inside a shortcode's brackets
        }
        $parts[$i] = $before . '<a href="' . esc_url($url) . '">' . $m[0][0] . '</a>' . substr($part, $pos + strlen($m[0][0]));
        $done = true;
    }
    return $done ? implode('', $parts) : null;
}

/**
 * Undo one link change without losing anything done to the page since. Untouched page: the exact old content goes back.
 * Edited page: only our link is taken out, and everything else stays.
 */
function qr_undo_link($post_id, $row) {
    $post = get_post($post_id);
    if (!$post) {
        return new WP_Error('qr_missing', 'Post not found.', array('status' => 404));
    }
    $now = $post->post_content;
    $old = (string) $row->old_value;
    $value = (string) maybe_unserialize($row->new_value);
    if ($row->kind === 'internal_link') {
        $ours = qr_link_phrase($old, sanitize_text_field($value), $row->target);
    } else {
        list($ours) = qr_swap_link($old, $row->target, $value === 'REMOVE' ? 'REMOVE' : esc_url_raw($value));
    }
    // The second case is a page saved by connector 1.7 or older, which lost its maps, forms and scripts: this brings them back.
    if ($now === $ours || $now === $old || ($ours !== null && $now === wp_unslash(wp_filter_post_kses(wp_slash($ours))))) {
        return qr_save_content($post_id, $old);
    }
    $n = 0;
    $fixed = $now;
    if ($row->kind === 'internal_link') {
        $words = implode('(?:\s|&nbsp;)+', array_map(function ($w) { return preg_quote($w, '/'); }, preg_split('/\s+/', trim($value))));
        $fixed = preg_replace('/<a\b[^>]*\shref=(["\'])' . preg_quote(esc_url($row->target), '/') . '\1[^>]*>(' . $words . ')<\/a>/iu', '$2', $now, 1, $n);
    } elseif ($value !== 'REMOVE') {
        list(, $already) = qr_swap_link($old, $value, $value);
        if (!$already) {   // the page had no other link to the new address, so every one there now is ours
            list($fixed, $n) = qr_swap_link($now, $value, $row->target);
        }
    }
    if (!$n || $fixed === null) {
        return new WP_Error('qr_edited', 'This page was edited after the fix, so undoing it could lose that work. '
            . 'Change the link back in WordPress, or restore an earlier revision there.', array('status' => 409));
    }
    return qr_save_content($post_id, $fixed);
}

/* ------------------------------------------------------------------ 301 redirects for missing pages (1.3) */

function qr_redirects() {
    $r = get_option('qr_redirects', array());
    return is_array($r) ? $r : array();
}

function qr_redirect_key($url) {
    $path = (string) wp_parse_url($url, PHP_URL_PATH);
    return '/' . trim(strtolower(rawurldecode($path)), '/');
}

// Only ever fires on a 404, so a real page always wins over a Query Rocket redirect.
add_action('template_redirect', function () {
    if (!is_404()) {
        return;
    }
    $map = qr_redirects();
    if (!$map) {
        return;
    }
    $key = qr_redirect_key((isset($_SERVER['REQUEST_URI']) ? wp_unslash($_SERVER['REQUEST_URI']) : ''));
    if (isset($map[$key]) && qr_fetch_url_allowed($map[$key])) {
        wp_redirect($map[$key], 301, 'Query Rocket');
        exit;
    }
}, 1);

// With no SEO plugin, WordPress prints the canonical itself; let a Query Rocket fix set it.
add_filter('get_canonical_url', function ($url, $post) {
    if (qr_seo_plugin() === 'none' && $post) {
        $c = get_post_meta($post->ID, '_qr_canonical', true);
        if ($c) {
            return $c;
        }
    }
    return $url;
}, 99, 2);


/* ------------------------------------------------------------------ technical fixes */
/*
 * Fixes that aren't stored in a post: they're kept in one setting and used as the page, sitemap or robots.txt is sent out.
 * The page itself is never edited, so rolling one back simply stops doing it. Works the same with any theme or builder.
 *   h1       page => array('how' => 'first' | 'promote', 'text' => heading)   one main heading per page
 *   https    page => array of http:// addresses to load over https
 *   schema   page => 1   repair structured data that isn't valid JSON, or leave it out
 *   sitemap  page => post or term it belongs to ('' if none)   leave it out of the sitemap
 *   ai_bots  list of AI crawlers robots.txt should stop blocking
 *   llms     the text of /llms.txt
 */

function qr_tech($part = '') {
    $t = get_option('qr_tech', array());
    $t = is_array($t) ? $t : array();
    if ($part === '') {
        return $t;
    }
    return isset($t[$part]) && is_array($t[$part]) ? $t[$part] : array();
}

/** Save one entry (null removes it) and return what was there before, or null. */
function qr_tech_set($part, $key, $value) {
    $t = qr_tech();
    if (!isset($t[$part]) || !is_array($t[$part])) {
        $t[$part] = array();
    }
    $old = isset($t[$part][$key]) ? $t[$part][$key] : null;
    if ($value === null) {
        unset($t[$part][$key]);
    } else {
        $t[$part][$key] = $value;
    }
    update_option('qr_tech', $t, true);
    if ($part === 'sitemap') {
        qr_refresh_sitemap();
    }
    return $old;
}

/** SEO plugins keep a saved copy of the sitemap. */
function qr_refresh_sitemap() {
    try {
        if (class_exists('\RankMath\Sitemap\Cache') && method_exists('\RankMath\Sitemap\Cache', 'invalidate_storage')) {
            \RankMath\Sitemap\Cache::invalidate_storage();
        }
        if (class_exists('WPSEO_Sitemaps_Cache') && method_exists('WPSEO_Sitemaps_Cache', 'clear')) {
            WPSEO_Sitemaps_Cache::clear();
        }
    } catch (Throwable $e) {
        // The copy runs out by itself.
        return;
    }
}

function qr_plain($html) {
    return trim(preg_replace('/\s+/u', ' ', html_entity_decode(wp_strip_all_tags($html), ENT_QUOTES | ENT_HTML5, 'UTF-8')));
}

/** Everything a heading could be mistaken for inside: comments, scripts, styles and templates are stepped over whole. */
define('QR_SKIP', '<!--.*?-->|<script\b.*?<\/script>|<style\b.*?<\/style>|<template\b.*?<\/template>|<noscript\b.*?<\/noscript>');

function qr_fix_h1($html, $how, $text) {
    if ($how === 'first') {
        $seen = 0;
        return preg_replace_callback('/' . QR_SKIP . '|<(\/?)h1\b/is', function ($m) use (&$seen) {
            if (!isset($m[1])) {
                return $m[0];
            }
            if ($m[1] === '') {
                $seen++;
            }
            return $seen > 1 ? '<' . $m[1] . 'h2' : $m[0];
        }, $html);
    }
    $has = false;
    preg_replace_callback('/' . QR_SKIP . '|(<h1\b)/is', function ($m) use (&$has) {
        $has = $has || isset($m[1]);
        return '';
    }, $html);
    if ($has) {
        return $html;  // someone added a main heading since
    }
    $done = false;
    return preg_replace_callback('/' . QR_SKIP . '|<h([2-6])\b([^>]*)>(.*?)<\/h\1>/is', function ($m) use (&$done, $text) {
        if ($done || !isset($m[1]) || qr_plain($m[3]) !== $text) {
            return $m[0];
        }
        $done = true;
        return '<h1' . $m[2] . '>' . $m[3] . '</h1>';
    }, $html);
}

function qr_fix_schema($html) {
    return preg_replace_callback('/(<script\b[^>]*application\/ld\+json[^>]*>)(.*?)<\/script>/is', function ($m) {
        if (json_decode($m[2]) !== null) {
            return $m[0];
        }
        $try = preg_replace('/^\s*(?:<!--|\/\*\s*<!\[CDATA\[\s*\*\/|\/\/\s*<!\[CDATA\[|<!\[CDATA\[)|(?:-->|\/\*\s*\]\]>\s*\*\/|\/\/\s*\]\]>|\]\]>)\s*$/', '', trim($m[2]));
        $try = preg_replace('/[\x00-\x1F]+/', ' ', $try);           // line breaks inside text
        $try = preg_replace('/,(\s*[}\]])/', '$1', $try);           // a comma after the last item
        $data = json_decode($try);
        // Google already ignores a broken block completely, so leaving it out loses nothing.
        return is_object($data) || is_array($data) ? $m[1] . wp_json_encode($data, JSON_HEX_TAG | JSON_UNESCAPED_UNICODE) . '</script>' : '';
    }, $html);
}

function qr_fix_page($html) {
    if (stripos($html, '</html>') === false) {
        return $html;  // a download, a feed, or part of a page
    }
    $key = qr_redirect_key(isset($_SERVER['REQUEST_URI']) ? wp_unslash($_SERVER['REQUEST_URI']) : '');
    $https = qr_tech('https');
    $h1 = qr_tech('h1');
    $schema = qr_tech('schema');
    $out = $html;
    if (isset($https[$key])) {
        foreach ((array) $https[$key] as $u) {
            $s = 'https' . substr($u, 4);
            $out = str_replace(array($u, esc_attr($u), str_replace('&', '&#038;', $u)), array($s, esc_attr($s), str_replace('&', '&#038;', $s)), $out);
        }
    }
    if (isset($h1[$key])) {
        $try = qr_fix_h1($out, $h1[$key]['how'], $h1[$key]['text']);
        $out = is_string($try) ? $try : $out;  // null when the page is too big for the pattern: send it unchanged
    }
    if (isset($schema[$key])) {
        $try = qr_fix_schema($out);
        $out = is_string($try) ? $try : $out;
    }
    return $out;
}

add_action('template_redirect', function () {
    foreach (array('ct_builder', 'oxygen_iframe', 'breakdance', 'breakdance_iframe', 'oxygen', 'preview', 'elementor-preview', 'fl_builder', 'et_fb') as $q) {
        if (isset($_GET[$q])) {
            return;  // someone is editing: show the page exactly as it's stored
        }
    }
    if (is_feed() || is_robots() || is_trackback()) {
        return;
    }
    $key = qr_redirect_key(isset($_SERVER['REQUEST_URI']) ? wp_unslash($_SERVER['REQUEST_URI']) : '');
    $t = qr_tech();
    if (isset($t['h1'][$key]) || isset($t['https'][$key]) || isset($t['schema'][$key])) {
        ob_start('qr_fix_page');
    }
}, 2);

function qr_sitemap_hidden($url) {
    $out = qr_tech('sitemap');
    return $out && $url && array_key_exists(qr_redirect_key($url), $out);
}

add_filter('rank_math/sitemap/entry', function ($entry) {
    return is_array($entry) && !empty($entry['loc']) && qr_sitemap_hidden($entry['loc']) ? false : $entry;
}, 99);
add_filter('wpseo_sitemap_entry', function ($entry) {
    return is_array($entry) && !empty($entry['loc']) && qr_sitemap_hidden($entry['loc']) ? false : $entry;
}, 99);

/** WordPress's own sitemap chooses by post or term, not by address. */
function qr_sitemap_ids($type) {
    $ids = array();
    foreach (qr_tech('sitemap') as $ref) {
        if (strpos((string) $ref, $type . ':') === 0) {
            $ids[] = intval(substr($ref, strlen($type) + 1));
        }
    }
    return $ids;
}
add_filter('wp_sitemaps_posts_query_args', function ($args) {
    $ids = qr_sitemap_ids('post');
    if ($ids) {
        $args['post__not_in'] = array_merge(isset($args['post__not_in']) ? (array) $args['post__not_in'] : array(), $ids);
    }
    return $args;
}, 99);
add_filter('wp_sitemaps_taxonomies_query_args', function ($args) {
    $ids = qr_sitemap_ids('term');
    if ($ids) {
        $args['exclude'] = array_merge(isset($args['exclude']) ? wp_parse_id_list($args['exclude']) : array(), $ids);
    }
    return $args;
}, 99);

/** Take the listed crawlers out of every robots.txt group. A group left with nobody goes; Sitemap lines always stay. */
function qr_allow_bots($robots, $bots) {
    $bots = array_map('strtolower', $bots);
    $out = array();
    $agents = array();
    $rules = array();
    $flush = function () use (&$out, &$agents, &$rules, $bots) {
        $keep = array();
        foreach ($agents as $a) {
            if (!in_array(strtolower(trim(preg_replace('/#.*/', '', substr($a, strpos($a, ':') + 1)))), $bots, true)) {
                $keep[] = $a;
            }
        }
        foreach ($rules as $line) {
            if (!$agents || $keep || stripos(ltrim($line), 'sitemap:') === 0) {
                $keep[] = $line;
            }
        }
        $out = array_merge($out, $keep);
        $agents = array();
        $rules = array();
    };
    foreach (preg_split('/\r\n|\r|\n/', (string) $robots) as $line) {
        if (stripos(ltrim($line), 'user-agent:') === 0) {
            if (array_filter($rules, 'trim')) {
                $flush();
            }
            $agents[] = $line;
        } else {
            $rules[] = $line;
        }
    }
    $flush();
    return implode("\n", $out);
}
add_filter('robots_txt', function ($robots) {
    $bots = qr_tech('ai_bots');
    return $bots ? qr_allow_bots($robots, array_keys($bots)) : $robots;
}, 9999);

// A real llms.txt file, or one from an SEO plugin that answers earlier, always wins.
add_action('init', function () {
    $t = qr_tech('llms');
    if (empty($t['text']) || !isset($_SERVER['REQUEST_URI'])) {
        return;
    }
    $home = '/' . trim((string) wp_parse_url(home_url('/'), PHP_URL_PATH), '/');
    if (qr_redirect_key(wp_unslash($_SERVER['REQUEST_URI'])) !== qr_redirect_key(rtrim($home, '/') . '/llms.txt')) {
        return;
    }
    status_header(200);
    header('Content-Type: text/plain; charset=utf-8');
    header('X-Robots-Tag: noindex');
    echo $t['text'];  // plain text, cleaned when it was saved
    exit;
}, 99);

/** Apply a technical fix. Returns array(part, key, new value, object) or an error. */
function qr_tech_plan($kind, $url, $value, $target) {
    if (!qr_fetch_url_allowed($url)) {
        return new WP_Error('qr_host', 'That address isn\'t on this site.', array('status' => 422));
    }
    $key = qr_redirect_key($url);
    if (in_array($kind, array('heading', 'https_files', 'schema_clean'), true) && wp_parse_url($url, PHP_URL_QUERY)) {
        return new WP_Error('qr_unsupported', 'This fix only works on addresses without a question mark.', array('status' => 422));
    }
    if ($kind === 'heading') {
        $text = qr_plain($value);
        if (!in_array($target, array('first', 'promote'), true) || $text === '') {
            return new WP_Error('qr_heading', 'No heading was chosen.', array('status' => 422));
        }
        return array('h1', $key, array('how' => $target, 'text' => $text));
    }
    if ($kind === 'https_files') {
        $urls = array();
        foreach (preg_split('/\s+/', $value) as $u) {
            if (strpos($u, 'http://') === 0 && strlen($u) < 2000 && !preg_match('/["\'<>]/', $u)) {
                $urls[] = $u;
            }
        }
        $all = qr_tech('https');
        $urls = array_values(array_unique(array_merge(isset($all[$key]) ? (array) $all[$key] : array(), array_slice($urls, 0, 50))));
        return $urls ? array('https', $key, $urls) : new WP_Error('qr_https', 'No http addresses were given.', array('status' => 422));
    }
    if ($kind === 'schema_clean') {
        return array('schema', $key, 1);
    }
    if ($kind === 'sitemap_out') {
        if ($key === '/') {
            return new WP_Error('qr_home', 'The homepage always stays in the sitemap.', array('status' => 422));
        }
        return array('sitemap', $key, (string) qr_resolve($url));
    }
    if ($kind === 'llms_txt') {
        if (file_exists(ABSPATH . 'llms.txt')) {
            return new WP_Error('qr_file', 'This site already has a real llms.txt file. Change that file instead.', array('status' => 422));
        }
        $text = trim(wp_strip_all_tags($value));
        return $text === '' ? new WP_Error('qr_llms', 'The text is empty.', array('status' => 422)) : array('llms', 'text', substr($text, 0, 60000) . "\n");
    }
    if (file_exists(ABSPATH . 'robots.txt')) {
        return new WP_Error('qr_file', 'This site has a real robots.txt file, which WordPress can\'t change. Edit it on the server and remove the blocks for the AI crawlers.', array('status' => 422));
    }
    return null;
}

define('QR_TECH_KINDS', array('heading', 'https_files', 'schema_clean', 'sitemap_out', 'llms_txt', 'allow_ai_bots'));

function qr_tech_apply($fix_id, $kind, $url, $value, $target) {
    $plan = qr_tech_plan($kind, $url, $value, $target);
    if (is_wp_error($plan)) {
        return $plan;
    }
    if ($kind === 'allow_ai_bots') {
        $old = qr_tech('ai_bots');
        $new = $old;
        foreach (explode(',', $value) as $b) {
            $b = trim($b);
            if (preg_match('/^[A-Za-z0-9._-]{2,40}$/', $b)) {
                $new[$b] = 1;
            }
        }
        if (!$new) {
            return new WP_Error('qr_bots', 'No crawlers were given.', array('status' => 422));
        }
        $t = qr_tech();
        $t['ai_bots'] = $new;
        update_option('qr_tech', $t, true);
        $id = qr_log($fix_id, 'site', $kind, 'ai_bots', $old, $new);
    } else {
        list($part, $key, $new) = $plan;
        $old = qr_tech_set($part, $key, $new);
        $id = qr_log($fix_id, 'site', $kind, $part . '|' . $key, $old === null ? array('none' => 1) : array('was' => $old), $new);
    }
    $ref = qr_resolve($url);
    qr_purge($ref ? $ref : 'site:0');
    return array('ok' => true, 'change_id' => $id, 'object' => $ref ? $ref : 'site');
}

function qr_tech_undo($row) {
    if ($row->kind === 'allow_ai_bots') {
        $t = qr_tech();
        $t['ai_bots'] = (array) $row->old_value;
        update_option('qr_tech', $t, true);
        return true;
    }
    list($part, $key) = array_pad(explode('|', $row->target, 2), 2, '');
    qr_tech_set($part, $key, is_array($row->old_value) && array_key_exists('was', $row->old_value) ? $row->old_value['was'] : null);
    return true;
}


/* ------------------------------------------------------------------ page builder data (Oxygen 6 / Breakdance) */
/*
 * Off unless BOTH switches are on: "Allow page builder edits" in Settings > Query Rocket here, and the matching
 * setting in the Query Rocket hub. Every edit backs up the page's entire builder data first, so rollback restores it exactly.
 */

function qr_builder_allowed() {
    return (bool) get_option('qr_allow_builder', false);
}

function qr_builder_meta_keys() {
    return apply_filters('qr_builder_meta_keys', array('_oxygen_data', '_breakdance_data', 'ct_builder_json'));
}

/** One layer of JSON inside the builder data, and how it was written. */
class QR_Json_Layer {
    public $json;
    public $fmt;
    public function __construct($json, $fmt) {
        $this->json = $json;
        $this->fmt = $fmt;
    }
}

/** Decode JSON that may itself contain JSON-encoded strings (Breakdance nests the tree this way). */
function qr_decode_layers($value, &$layers) {
    if (is_string($value)) {
        $t = ltrim($value);
        if ($t !== '' && ($t[0] === '{' || $t[0] === '[')) {
            $d = json_decode($value);   // objects stay objects, so {} never comes back as []
            if (json_last_error() === JSON_ERROR_NONE && (is_array($d) || is_object($d))) {
                $layers++;
                // Remember how this layer was written so saving it back changes only what we edited.
                return new QR_Json_Layer(qr_decode_layers($d, $layers), array('slashes' => strpos($value, '\\/') !== false, 'unicode' => (bool) preg_match('/\\\\u[0-9a-fA-F]{4}/', $value)));
            }
        }
        return $value;
    }
    if (is_array($value)) {
        foreach ($value as $k => $v) {
            $value[$k] = qr_decode_layers($v, $layers);
        }
    } elseif ($value instanceof stdClass) {
        foreach (get_object_vars($value) as $k => $v) {
            $value->{$k} = qr_decode_layers($v, $layers);
        }
    }
    return $value;
}

function qr_encode_layers($value) {
    if ($value instanceof QR_Json_Layer) {
        $flags = JSON_PRESERVE_ZERO_FRACTION | ($value->fmt['slashes'] ? 0 : JSON_UNESCAPED_SLASHES) | ($value->fmt['unicode'] ? 0 : JSON_UNESCAPED_UNICODE);
        return wp_json_encode(qr_encode_layers($value->json), $flags);
    }
    if (is_array($value)) {
        foreach ($value as $k => $v) {
            $value[$k] = qr_encode_layers($v);
        }
    } elseif ($value instanceof stdClass) {
        $value = clone $value;
        foreach (get_object_vars($value) as $k => $v) {
            $value->{$k} = qr_encode_layers($v);
        }
    }
    return $value;
}

function qr_builder_data($post_id) {
    foreach (qr_builder_meta_keys() as $key) {
        $raw = get_post_meta($post_id, $key, true);
        if ($raw === '' || $raw === null || $raw === false) {
            continue;
        }
        $layers = 0;
        $tree = qr_decode_layers($raw, $layers);
        if ($layers > 0 || is_array($raw)) {
            return array('key' => $key, 'raw' => $raw, 'tree' => $tree);
        }
    }
    return null;
}

function qr_same_image($a, $b) {
    $a = qr_normalize_src((string) $a);
    $b = qr_normalize_src((string) $b);
    if ($a === '' || $b === '') {
        return false;
    }
    // Same file by its place in the uploads folder (so a CDN address matches), never by name alone: 2023/front.jpg
    // and 2025/front.jpg are different photos.
    $place = function ($u) {
        $p = (string) wp_parse_url($u, PHP_URL_PATH);
        $at = strpos($p, '/uploads/');
        return $at === false ? $p : substr($p, $at);
    };
    return $a === $b || ($place($a) !== '' && $place($a) === $place($b));
}

/** Set alt on every builder element whose image URL matches. Returns the number changed. */
function qr_tree_set_alt(&$node, $src, $alt) {
    $n = 0;
    if (!is_array($node) && !is_object($node)) {
        return 0;
    }
    $has_image = false;
    foreach ($node as $k => $v) {
        if (is_string($v) && in_array(strtolower((string) $k), array('url', 'src', 'image', 'image_url'), true) && qr_same_image($v, $src)) {
            $has_image = true;
        }
    }
    if ($has_image) {
        if (is_object($node)) {
            $node->alt = $alt;
        } else {
            $node['alt'] = $alt;
        }
        $n++;
    }
    foreach ($node as $k => &$child) {
        if (is_array($child) || is_object($child)) {
            $n += qr_tree_set_alt($child, $src, $alt);
        }
    }
    unset($child);
    return $n;
}

/** Replace a link URL in link-like fields. Returns the number changed. */
function qr_tree_replace_link(&$node, $candidates, $new_url) {
    $n = 0;
    if (!is_array($node) && !is_object($node)) {
        return 0;
    }
    foreach ($node as $k => &$v) {
        if (is_array($v) || is_object($v)) {
            $n += qr_tree_replace_link($v, $candidates, $new_url);
        } elseif (is_string($v) && in_array(strtolower((string) $k), array('url', 'href', 'link', 'link_url'), true)) {
            foreach ($candidates as $c) {
                if (untrailingslashit($v) === untrailingslashit($c)) {
                    $v = $new_url;
                    $n++;
                    break;
                }
            }
        }
    }
    unset($v);
    return $n;
}

/** Does this page's builder data contain a link to $url? (Raw text search: works for any nesting.) */
function qr_builder_contains($post_id, $url) {
    $data = qr_builder_data($post_id);
    if (!$data) {
        return false;
    }
    $raw = is_string($data['raw']) ? $data['raw'] : wp_json_encode($data['raw']);
    // Builder data can be JSON inside JSON, so undo escaping layer by layer until it stops changing.
    for ($i = 0; $i < 5; $i++) {
        $next = str_replace(array('\\\\', '\\/', '\\"'), array('\\', '/', '"'), $raw);
        if ($next === $raw) {
            break;
        }
        $raw = $next;
    }
    $path = (string) wp_parse_url($url, PHP_URL_PATH);
    foreach (array_unique(array_filter(array(untrailingslashit($url), untrailingslashit($path)))) as $c) {
        // The URL must end right there (optional slash, then a quote), so /parts doesn't match /parts-list.
        if (preg_match('#' . preg_quote($c, '#') . '/?["\']#', $raw)) {
            return true;
        }
    }
    return false;
}

/** Apply an edit to builder data. $dry_run reports what would change without saving. */
function qr_builder_edit($post_id, $kind, $target, $value, $dry_run = false) {
    if (!qr_builder_allowed()) {
        return new WP_Error('qr_builder_off', 'Page builder edits are turned off on this site (Settings > Query Rocket).', array('status' => 422));
    }
    $data = qr_builder_data($post_id);
    if (!$data) {
        return new WP_Error('qr_no_builder', 'This page has no page builder data Query Rocket recognizes.', array('status' => 422));
    }
    $tree = $data['tree'];
    if ($kind === 'image_alt') {
        $count = qr_tree_set_alt($tree, $target, sanitize_text_field($value));
    } else {
        if ($value === 'REMOVE') {
            return new WP_Error('qr_builder_remove', 'Removing a link inside page builder data isn\'t supported. Pick a replacement page instead.', array('status' => 422));
        }
        $path = wp_parse_url($target, PHP_URL_PATH);
        $count = qr_tree_replace_link($tree, array_filter(array($target, $path)), esc_url_raw($value));
    }
    if (!$count) {
        return new WP_Error('qr_builder_not_found', 'Couldn\'t find that ' . ($kind === 'image_alt' ? 'image' : 'link') . ' in the page builder data.', array('status' => 422));
    }
    if ($dry_run) {
        return array('changes' => $count, 'meta_key' => $data['key']);
    }
    $encoded = qr_encode_layers($tree);
    update_post_meta($post_id, $data['key'], wp_slash($encoded));
    return array('changes' => $count, 'meta_key' => $data['key'], 'old' => $data['raw']);
}

/* ------------------------------------------------------------------ noindex (only when you choose it in Query Rocket) */

/** Where this page's noindex setting lives: array(meta type, object id, meta key). */
function qr_robots_slot($ref) {
    list($type, $id) = array_pad(explode(':', $ref, 2), 2, '');
    if ($type !== 'post' && $type !== 'term') {
        return new WP_Error('qr_unsupported', 'Noindex can only be set on posts, pages, and archive terms.', array('status' => 422));
    }
    $p = qr_seo_plugin();
    if ($p === 'yoast' && $type === 'term') {
        return new WP_Error('qr_unsupported', 'Yoast archive noindex is not supported yet. Set it in Yoast for this term.', array('status' => 422));
    }
    $key = $p === 'rankmath' ? 'rank_math_robots' : ($p === 'yoast' ? '_yoast_wpseo_meta-robots-noindex' : '_qr_noindex');
    return array($type, intval($id), $key);
}

function qr_set_noindex($ref) {
    $slot = qr_robots_slot($ref);
    if (is_wp_error($slot)) {
        return $slot;
    }
    list($type, $id, $key) = $slot;
    $old = get_metadata($type, $id, $key, true);
    if ($key === 'rank_math_robots') {
        $robots = array_values(array_diff((array) ($old ? $old : array()), array('index', '')));
        $robots[] = 'noindex';
        update_metadata($type, $id, $key, array_values(array_unique($robots)));
    } else {
        update_metadata($type, $id, $key, '1');
    }
    return array('slot' => $type . ':' . $id . ':' . $key, 'old' => $old);
}

/** Let Google show a page again: takes off a noindex, including one that comes from the SEO plugin's general settings. */
function qr_set_index($ref) {
    $slot = qr_robots_slot($ref);
    if (is_wp_error($slot)) {
        return $slot;
    }
    list($type, $id, $key) = $slot;
    $old = get_metadata($type, $id, $key, true);
    if ($key === 'rank_math_robots') {
        $robots = array_values(array_diff((array) ($old ? $old : array()), array('noindex', 'index', '')));
        array_unshift($robots, 'index');
        update_metadata($type, $id, $key, $robots);
    } elseif ($key === '_qr_noindex') {
        delete_metadata($type, $id, $key);
    } else {
        update_metadata($type, $id, $key, '2');  // Yoast: 2 means "yes, show it"
    }
    return array('slot' => $type . ':' . $id . ':' . $key, 'old' => $old);
}

/** Put back exactly what was there before (including "nothing"). */
function qr_restore_meta($slot, $old) {
    list($type, $id, $key) = array_pad(explode(':', $slot, 3), 3, '');
    if ($old === '' || $old === null || $old === false || $old === array()) {
        delete_metadata($type, intval($id), $key);
    } else {
        update_metadata($type, intval($id), $key, $old);
    }
    return true;
}

// With no SEO plugin, Query Rocket outputs the noindex tag itself.
add_filter('wp_robots', function ($robots) {
    if (qr_seo_plugin() !== 'none') {
        return $robots;
    }
    $on = false;
    if (is_singular()) {
        $on = (bool) get_post_meta(get_queried_object_id(), '_qr_noindex', true);
    } elseif (is_category() || is_tag() || is_tax()) {
        $on = (bool) get_term_meta(get_queried_object_id(), '_qr_noindex', true);
    }
    if ($on) {
        $robots['noindex'] = true;
        unset($robots['index']);
    }
    return $robots;
}, 99);

/* ------------------------------------------------------------------ REST */

add_action('rest_api_init', function () {
    $auth = array('permission_callback' => 'qr_verify_request');
    register_rest_route(QR_NS, '/status', $auth + array('methods' => 'GET', 'callback' => 'qr_rest_status'));
    register_rest_route(QR_NS, '/updates', $auth + array('methods' => 'POST', 'callback' => 'qr_rest_updates'));
    register_rest_route(QR_NS, '/pages', $auth + array('methods' => 'POST', 'callback' => 'qr_rest_pages'));
    register_rest_route(QR_NS, '/apply', $auth + array('methods' => 'POST', 'callback' => 'qr_rest_apply'));
    register_rest_route(QR_NS, '/rollback', $auth + array('methods' => 'POST', 'callback' => 'qr_rest_rollback'));
    register_rest_route(QR_NS, '/fetch', $auth + array('methods' => 'POST', 'callback' => 'qr_rest_fetch'));
    register_rest_route(QR_NS, '/collect-config', $auth + array('methods' => 'POST', 'callback' => 'qr_rest_collect_config'));
    register_rest_route(QR_NS, '/draft', $auth + array('methods' => 'POST', 'callback' => 'qr_rest_draft'));
    register_rest_route(QR_NS, '/media', $auth + array('methods' => 'POST', 'callback' => 'qr_rest_media_list'));
    register_rest_route(QR_NS, '/media-upload', $auth + array('methods' => 'POST', 'callback' => 'qr_rest_media_upload'));
    register_rest_route(QR_NS, '/media-alt', $auth + array('methods' => 'POST', 'callback' => 'qr_rest_media_alt'));
    register_rest_route(QR_NS, '/reviews', $auth + array('methods' => 'POST', 'callback' => 'qr_rest_reviews'));
    register_rest_route(QR_NS, '/widget', $auth + array('methods' => 'POST', 'callback' => 'qr_rest_widget'));
    register_rest_route(QR_NS, '/schema', $auth + array('methods' => 'POST', 'callback' => 'qr_rest_schema'));
    // Public: the visitor's browser sends events here, on this site's own domain (first-party).
    register_rest_route(QR_NS, '/t', array('methods' => 'POST', 'callback' => 'qr_rest_track', 'permission_callback' => '__return_true'));
});

function qr_rest_status() {
    nocache_headers();
    return array(
        'ok' => true, 'plugin_version' => QR_VERSION, 'wp_version' => get_bloginfo('version'),
        'seo_plugin' => qr_seo_plugin(), 'home' => home_url('/'), 'time' => time(),
        'builder_allowed' => qr_builder_allowed(), 'can_fetch' => true, 'can_noindex' => true,
        'collect' => qr_collect_settings(), 'update_hub' => qr_update_hub(),
        'kinds' => array('title', 'meta_description', 'focus_keyword', 'image_alt', 'schema_local_business', 'noindex',
                         'broken_link', 'redirected_link', 'internal_link', 'redirect_301', 'canonical', 'index',
                         'heading', 'https_files', 'schema_clean', 'sitemap_out', 'llms_txt', 'allow_ai_bots'),
        'builder' => defined('OXYGEN_VERSION') || defined('__BREAKDANCE_VERSION') || defined('__JENGA_VERSION__') || function_exists('oxygen_vsb_register_condition') ? 'oxygen' : '',
    );
}

/** Content from Query Rocket arrives as a draft post: a person reviews and publishes it in WordPress. Never published here. */
function qr_term_ids($names, $taxonomy) {
    $ids = array();
    foreach (array_slice((array) $names, 0, 20) as $name) {
        $name = sanitize_text_field((string) $name);
        if ($name === '') {
            continue;
        }
        $term = get_term_by('name', $name, $taxonomy);
        if (!$term) {
            $made = wp_insert_term($name, $taxonomy);
            if (is_wp_error($made)) {
                continue;
            }
            $ids[] = intval($made['term_id']);
        } else {
            $ids[] = intval($term->term_id);
        }
    }
    return $ids;
}

/* A draft from Query Rocket's editor. Always a draft: a person publishes it in WordPress. */
function qr_rest_draft(WP_REST_Request $request) {
    $p = $request->get_json_params();
    $title = isset($p['title']) ? sanitize_text_field($p['title']) : '';
    $html = isset($p['html']) ? wp_kses_post($p['html']) : '';
    if ($title === '' || $html === '') {
        return new WP_Error('qr_draft', 'A title and content are needed.', array('status' => 400));
    }
    $type = isset($p['type']) && $p['type'] === 'page' ? 'page' : 'post';
    $fields = array('post_title' => $title, 'post_content' => $html);
    if (!empty($p['slug'])) {
        $fields['post_name'] = sanitize_title($p['slug']);
    }
    if (isset($p['excerpt'])) {
        $fields['post_excerpt'] = sanitize_textarea_field($p['excerpt']);
    }
    $existing = isset($p['post_id']) ? intval($p['post_id']) : 0;
    if ($existing && ($old = get_post($existing)) && $old->post_status === 'draft' && get_post_meta($existing, '_qr_draft', true)) {
        $fields['ID'] = $existing;
        $id = wp_update_post(wp_slash($fields), true);
    } else {
        $fields['post_status'] = 'draft';
        $fields['post_type'] = $type;
        $id = wp_insert_post(wp_slash($fields), true);
        if (!is_wp_error($id)) {
            update_post_meta($id, '_qr_draft', 1);
        }
    }
    if (is_wp_error($id)) {
        return $id;
    }
    if ($type === 'post') {
        if (isset($p['categories'])) {
            $cats = qr_term_ids($p['categories'], 'category');
            if ($cats) {
                wp_set_post_categories($id, $cats);
            }
        }
        if (isset($p['tags'])) {
            wp_set_post_tags($id, array_map('sanitize_text_field', array_slice((array) $p['tags'], 0, 30)));
        }
    }
    if (!empty($p['featured_id'])) {
        $fid = intval($p['featured_id']);
        if (get_post_type($fid) === 'attachment' && wp_attachment_is_image($fid)) {
            set_post_thumbnail($id, $fid);
        }
    }
    foreach (array('meta_title' => 'title', 'meta_description' => 'description', 'focus_keyword' => 'focus') as $key => $field) {
        if (isset($p[$key]) && $p[$key] !== '') {
            qr_set_field('post:' . $id, $field, sanitize_text_field($p[$key]));
        }
    }
    return array('ok' => true, 'post_id' => $id, 'edit_url' => admin_url('post.php?post=' . $id . '&action=edit'),
                 'preview_url' => get_preview_post_link($id), 'seo_plugin' => qr_seo_plugin());
}

/* ------------------------------------------------------------------ forms, chat and booking from Lead Rocket */

function qr_rest_widget(WP_REST_Request $request) {
    $p = $request->get_json_params();
    $hub = isset($p['hub']) ? esc_url_raw($p['hub']) : '';
    if ($hub && stripos($hub, 'https://') !== 0 && stripos($hub, 'http://localhost') !== 0) {
        return new WP_Error('qr_hub', 'The hub address must use https.', array('status' => 400));
    }
    $key = isset($p['key']) ? preg_replace('/[^A-Za-z0-9_-]/', '', (string) $p['key']) : '';
    update_option('qr_widget', array('on' => !empty($p['on']) && $hub && $key, 'hub' => $hub, 'key' => substr($key, 0, 40)), false);
    return array('ok' => true);
}

function qr_widget_settings() {
    $w = get_option('qr_widget');
    return is_array($w) && !empty($w['on']) && !empty($w['hub']) && !empty($w['key']) ? $w : null;
}

function qr_send_paid_order_sms($order_id) {
    if (!function_exists('wc_get_order')) {
        return;
    }
    $order = wc_get_order($order_id);
    if (!$order || !$order->is_paid() || $order->get_meta('_qr_twilio_order_sms_queued')) {
        return;
    }
    $placed = $order->get_date_created();
    if ($placed && $placed->getTimestamp() < time() - 14 * DAY_IN_SECONDS) {
        return;   // finishing off an old order shouldn't text the customer about a payment from long ago
    }
    $c = qr_collect_settings();
    $secret = get_option('qr_secret');
    if (!$c['hub'] || !$c['site_id'] || !$secret) {
        return;
    }
    $name = trim($order->get_shipping_first_name() . ' ' . $order->get_shipping_last_name());
    if (!$name) {
        $name = trim($order->get_billing_first_name() . ' ' . $order->get_billing_last_name());
    }
    $address = array_filter(array(
        $order->get_shipping_address_1(), $order->get_shipping_address_2(),
        $order->get_shipping_city(), $order->get_shipping_state(),
        $order->get_shipping_postcode(), $order->get_shipping_country(),
    ));
    if (!$address) {
        $address = array_filter(array(
            $order->get_billing_address_1(), $order->get_billing_address_2(),
            $order->get_billing_city(), $order->get_billing_state(),
            $order->get_billing_postcode(), $order->get_billing_country(),
        ));
    }
    $products = array();
    foreach ($order->get_items() as $item) {
        $products[] = sanitize_text_field($item->get_name()) . ' × ' . absint($item->get_quantity());
        if (count($products) >= 8) {
            break;
        }
    }
    $body = wp_json_encode(array(
        'order' => (string) $order->get_order_number(),
        'phone' => (string) $order->get_billing_phone(),
        'name' => sanitize_text_field($name),
        'shipping_address' => sanitize_text_field(implode(', ', $address)),
        'products' => sanitize_text_field(implode('; ', $products)),
        'total' => (float) $order->get_total(),
        'currency' => (string) $order->get_currency(),
        'paid' => '1',
    ));
    // This is an at-most-once callback so duplicate payment/status hooks cannot send duplicate SMS.
    $order->update_meta_data('_qr_twilio_order_sms_queued', '1');
    $order->save_meta_data();
    $ts = (string) time();
    $sig = hash_hmac('sha256', $ts . "\n" . hash('sha256', $body), $secret);
    wp_remote_post(rtrim($c['hub'], '/') . '/crm/twilio/woocommerce-order/', array(
        'blocking' => false, 'timeout' => 2, 'body' => $body,
        'headers' => array('Content-Type' => 'application/json', 'X-QR-Site' => (string) $c['site_id'],
                           'X-QR-Timestamp' => $ts, 'X-QR-Signature' => $sig),
    ));
}

add_action('woocommerce_payment_complete', 'qr_send_paid_order_sms', 30);
add_action('woocommerce_order_status_processing', 'qr_send_paid_order_sms', 30);
add_action('woocommerce_order_status_completed', 'qr_send_paid_order_sms', 30);

add_action('wp_footer', function () {
    $w = qr_widget_settings();
    if (!$w || is_admin() || is_feed()) {
        return;
    }
    printf('<script src="%s" async></script>' . "\n", esc_url(rtrim($w['hub'], '/') . '/w/' . rawurlencode($w['key']) . '/loader.js'));
}, 30);

/** The business's details for search engines (schema.org LocalBusiness), from Local Rocket → Listings. */
function qr_rest_schema(WP_REST_Request $request) {
    $p = $request->get_json_params();
    $schema = isset($p['schema']) && is_array($p['schema']) ? $p['schema'] : null;
    if (!$schema || !isset($schema['@type'])) {
        delete_option('qr_schema');
        return array('ok' => true, 'removed' => true);
    }
    $json = wp_json_encode($schema, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);
    if (!$json || strlen($json) > 20000) {
        return new WP_Error('qr_schema', 'Schema too large.', array('status' => 400));
    }
    update_option('qr_schema', $json, true);
    return array('ok' => true);
}

add_action('wp_head', function () {
    $json = get_option('qr_schema');
    if (!$json || !(is_front_page() || is_home())) {
        return;
    }
    // Encode once more so nothing in the data can close the script tag.
    echo '<script type="application/ld+json">' . str_replace('</', '<\/', $json) . "</script>\n";
}, 5);

add_shortcode('query_rocket_form', function ($atts) {
    $atts = shortcode_atts(array('id' => ''), $atts);
    $id = preg_replace('/[^A-Za-z0-9_-]/', '', (string) $atts['id']);
    return $id ? '<div data-qr-form="' . esc_attr($id) . '"></div>' : '';
});

add_shortcode('query_rocket_booking', function ($atts) {
    $atts = shortcode_atts(array('service' => ''), $atts);
    return '<div data-qr-booking="' . esc_attr(sanitize_text_field($atts['service'])) . '"></div>';
});

/* ------------------------------------------------------------------ reviews widget: [query_rocket_reviews] */

function qr_rest_reviews(WP_REST_Request $request) {
    $p = $request->get_json_params();
    $clean = array(
        'on' => !empty($p['on']),
        'business' => sanitize_text_field(isset($p['business']) ? $p['business'] : ''),
        'rating' => isset($p['rating']) ? floatval($p['rating']) : 0,
        'total' => isset($p['total']) ? intval($p['total']) : 0,
        'write_url' => esc_url_raw(isset($p['write_url']) ? $p['write_url'] : ''),
        'reviews' => array(),
    );
    foreach (array_slice((array) (isset($p['reviews']) ? $p['reviews'] : array()), 0, 20) as $r) {
        $clean['reviews'][] = array(
            'author' => sanitize_text_field(isset($r['author']) ? $r['author'] : ''),
            'rating' => max(1, min(5, intval(isset($r['rating']) ? $r['rating'] : 5))),
            'text' => sanitize_textarea_field(isset($r['text']) ? $r['text'] : ''),
            'date' => sanitize_text_field(isset($r['date']) ? $r['date'] : ''),
            'reply' => sanitize_textarea_field(isset($r['reply']) ? $r['reply'] : ''),
        );
    }
    update_option('qr_reviews', $clean, false);
    return array('ok' => true, 'count' => count($clean['reviews']));
}

function qr_reviews_shortcode($atts) {
    $d = get_option('qr_reviews');
    if (!$d || empty($d['on']) || empty($d['reviews'])) {
        return '';
    }
    $atts = shortcode_atts(array('count' => 6), $atts);
    $stars = function ($n) { return str_repeat('★', $n) . str_repeat('☆', 5 - $n); };
    $out = '<div class="qr-reviews">';
    if (!empty($d['rating'])) {
        $out .= '<div class="qr-reviews__summary"><span class="qr-reviews__stars" aria-label="' . esc_attr(number_format($d['rating'], 1)) . ' out of 5">' . esc_html($stars((int) round($d['rating']))) . '</span> <b>' . esc_html(number_format($d['rating'], 1)) . '</b> · ' . intval($d['total']) . ' Google reviews</div>';
    }
    $out .= '<div class="qr-reviews__list">';
    foreach (array_slice($d['reviews'], 0, max(1, intval($atts['count']))) as $r) {
        $out .= '<figure class="qr-reviews__item"><div class="qr-reviews__stars" aria-label="' . intval($r['rating']) . ' out of 5">' . esc_html($stars($r['rating'])) . '</div>'
            . '<blockquote class="qr-reviews__text">' . esc_html($r['text']) . '</blockquote>'
            . '<figcaption class="qr-reviews__who">' . esc_html($r['author']) . ' · ' . esc_html($r['date']) . '</figcaption>'
            . ($r['reply'] ? '<div class="qr-reviews__reply"><b>' . esc_html($d['business']) . ':</b> ' . esc_html($r['reply']) . '</div>' : '')
            . '</figure>';
    }
    $out .= '</div>';
    if (!empty($d['write_url'])) {
        $out .= '<a class="qr-reviews__write" href="' . esc_url($d['write_url']) . '" target="_blank" rel="noopener">Leave us a Google review</a>';
    }
    $out .= '</div>';
    static $styled = false;
    if (!$styled) {
        $styled = true;
        $out = '<style>.qr-reviews{display:grid;gap:16px}.qr-reviews__list{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:16px}.qr-reviews__item{margin:0;padding:18px;border:1px solid rgba(0,0,0,.1);border-radius:10px;background:#fff}.qr-reviews__stars{color:#f5a623;letter-spacing:2px}.qr-reviews__text{margin:8px 0;font-size:15px;line-height:1.55}.qr-reviews__who{font-size:13px;opacity:.7}.qr-reviews__reply{margin-top:10px;font-size:13px;padding:8px 10px;background:rgba(0,0,0,.04);border-radius:6px}.qr-reviews__write{justify-self:start;font-weight:600}</style>' . $out;
    }
    return $out;
}
add_shortcode('query_rocket_reviews', 'qr_reviews_shortcode');

/* ------------------------------------------------------------------ media library (Query Rocket's image picker) */

function qr_media_item($id) {
    $id = intval($id);
    $meta = wp_get_attachment_metadata($id);
    $thumb = wp_get_attachment_image_src($id, 'medium');
    $file = get_attached_file($id);
    return array(
        'id' => $id,
        'url' => wp_get_attachment_url($id),
        'thumb' => $thumb ? $thumb[0] : wp_get_attachment_url($id),
        'title' => get_the_title($id),
        'alt' => (string) get_post_meta($id, '_wp_attachment_image_alt', true),
        'width' => isset($meta['width']) ? intval($meta['width']) : 0,
        'height' => isset($meta['height']) ? intval($meta['height']) : 0,
        'mime' => get_post_mime_type($id),
        'bytes' => ($file && file_exists($file)) ? filesize($file) : 0,
        'date' => get_post_time('c', true, $id),
    );
}

function qr_rest_media_list(WP_REST_Request $request) {
    $per = max(1, min(80, intval($request->get_param('per_page') ?: 40)));
    $page = max(1, intval($request->get_param('page') ?: 1));
    $args = array('post_type' => 'attachment', 'post_status' => 'inherit', 'post_mime_type' => 'image',
                  'posts_per_page' => $per, 'paged' => $page, 'orderby' => 'date', 'order' => 'DESC', 'fields' => 'ids');
    $search = sanitize_text_field((string) $request->get_param('search'));
    if ($search !== '') {
        $args['s'] = $search;
    }
    $q = new WP_Query($args);
    return array('items' => array_map('qr_media_item', $q->posts), 'total' => intval($q->found_posts), 'pages' => intval($q->max_num_pages));
}

function qr_rest_media_upload(WP_REST_Request $request) {
    $p = $request->get_json_params();
    $name = sanitize_file_name(isset($p['filename']) ? $p['filename'] : 'image.jpg');
    $data = isset($p['data']) ? base64_decode((string) $p['data'], true) : false;
    if (!$data || strlen($data) > 12 * 1024 * 1024) {
        return new WP_Error('qr_media', 'The image is missing or too large.', array('status' => 400));
    }
    if (!current_user_can('upload_files')) {
        // The request is signed by Query Rocket; uploads are attributed to the first administrator.
        $admins = get_users(array('role' => 'administrator', 'number' => 1, 'fields' => 'ID'));
        if ($admins) {
            wp_set_current_user(intval($admins[0]));
        }
    }
    require_once ABSPATH . 'wp-admin/includes/file.php';
    require_once ABSPATH . 'wp-admin/includes/image.php';
    require_once ABSPATH . 'wp-admin/includes/media.php';
    $tmp = wp_tempnam($name);
    file_put_contents($tmp, $data);
    $check = wp_check_filetype_and_ext($tmp, $name);
    if (empty($check['type']) || strpos($check['type'], 'image/') !== 0 || $check['type'] === 'image/svg+xml') {
        @unlink($tmp);
        return new WP_Error('qr_media', 'Only JPG, PNG, WebP and GIF images can be uploaded.', array('status' => 400));
    }
    if (!empty($check['proper_filename'])) {
        $name = $check['proper_filename'];
    }
    $id = media_handle_sideload(array('name' => $name, 'tmp_name' => $tmp), 0, isset($p['title']) ? sanitize_text_field($p['title']) : null);
    if (is_wp_error($id)) {
        @unlink($tmp);
        return $id;
    }
    if (!empty($p['alt'])) {
        update_post_meta($id, '_wp_attachment_image_alt', sanitize_text_field($p['alt']));
    }
    return qr_media_item($id);
}

function qr_rest_media_alt(WP_REST_Request $request) {
    $id = intval($request->get_param('id'));
    if (get_post_type($id) !== 'attachment') {
        return new WP_Error('qr_media', 'That image is gone.', array('status' => 404));
    }
    update_post_meta($id, '_wp_attachment_image_alt', sanitize_text_field((string) $request->get_param('alt')));
    return qr_media_item($id);
}

function qr_page_info($url) {
    $ref = qr_resolve($url);
    if (!$ref) {
        return array('url' => $url, 'object' => '', 'supported' => false);
    }
    return array(
        'url' => $url, 'object' => $ref, 'supported' => true, 'modified_gmt' => qr_modified($ref),
        'title_raw' => qr_get_field($ref, 'title'), 'description_raw' => qr_get_field($ref, 'description'),
        'focus_keyword' => strpos($ref, 'front:') === 0 ? '' : qr_get_field($ref, 'focus'),
    );
}

function qr_rest_pages(WP_REST_Request $request) {
    $urls = (array) $request->get_param('urls');
    $out = array();
    foreach (array_slice($urls, 0, 500) as $u) {
        $out[] = qr_page_info(esc_url_raw($u));
    }
    return array('seo_plugin' => qr_seo_plugin(), 'pages' => $out);
}

function qr_rest_apply(WP_REST_Request $request) {
    $fix_id = sanitize_text_field((string) $request->get_param('fix_id'));
    $kind = sanitize_key((string) $request->get_param('kind'));
    $url = esc_url_raw((string) $request->get_param('url'));
    $value = (string) $request->get_param('value');
    $target = (string) $request->get_param('target');
    $expected = $request->get_param('expected_old');

    $done = qr_existing_change($fix_id);
    if ($done) {
        return array('ok' => true, 'change_id' => (int) $done->id, 'already_applied' => true);
    }
    if ($kind === 'redirect_301') {
        $dest = esc_url_raw($value);
        if (!$dest || !qr_fetch_url_allowed($dest)) {
            return new WP_Error('qr_redirect_host', 'Redirects can only point to pages on this site.', array('status' => 422));
        }
        if (qr_resolve($url)) {
            return new WP_Error('qr_exists', 'There\'s a real page at this address now, so it wasn\'t redirected.', array('status' => 409));
        }
        $key = qr_redirect_key($url);
        if ($key === '/' || $key === qr_redirect_key($dest)) {
            return new WP_Error('qr_redirect_loop', 'That redirect would loop or move the homepage.', array('status' => 422));
        }
        $map = qr_redirects();
        $old = isset($map[$key]) ? $map[$key] : '';
        $map[$key] = $dest;
        update_option('qr_redirects', $map, true);
        $id = qr_log($fix_id, 'redirect', 'redirect_301', $key, $old, $dest);
        do_action('breeze_clear_all_cache');
        if (function_exists('wp_cache_clear_cache')) {
            wp_cache_clear_cache();
        }
        return array('ok' => true, 'change_id' => $id, 'object' => 'redirect');
    }
    if (in_array($kind, QR_TECH_KINDS, true)) {
        return qr_tech_apply($fix_id, $kind, $url, $value, $target);
    }
    $ref = qr_resolve($url);
    if (!$ref) {
        return new WP_Error('qr_unresolved', 'Couldn\'t match this URL to a post, page, or term.', array('status' => 404));
    }

    $fields = array('title' => 'title', 'meta_description' => 'description', 'focus_keyword' => 'focus', 'canonical' => 'canonical');
    if (isset($fields[$kind])) {
        $field = $fields[$kind];
        $value = $kind === 'canonical' ? esc_url_raw($value) : trim(wp_strip_all_tags($value));
        if ($kind === 'canonical' && (!$value || !qr_fetch_url_allowed($value))) {
            return new WP_Error('qr_canonical_host', 'A canonical can only point to a page on this site.', array('status' => 422));
        }
        $current = qr_get_field($ref, $field);
        if ($expected !== null && (string) $expected !== $current) {
            return new WP_Error('qr_conflict', 'This field changed since Query Rocket last read it. Someone may have edited it.', array('status' => 409, 'current' => $current));
        }
        $r = qr_set_field($ref, $field, $value);
        if (is_wp_error($r)) {
            return $r;
        }
        $id = qr_log($fix_id, $ref, $kind, '', $current, $value);
    } elseif ($kind === 'image_alt') {
        $alt = sanitize_text_field($value);
        $use_builder = $request->get_param('allow_builder') && qr_builder_allowed() && strpos($ref, 'post:') === 0;
        if ($use_builder && qr_builder_data(intval(substr($ref, 5)))) {
            $b = qr_builder_edit(intval(substr($ref, 5)), 'image_alt', $target, $alt);
            if (!is_wp_error($b)) {
                qr_log($fix_id, $ref, 'builder', $b['meta_key'], $b['old'], '');
            }
        }
        $old = qr_apply_alt($target, $alt);
        $id = qr_log($fix_id, $ref, $kind, $target, $old, $alt);
    } elseif ($kind === 'schema_local_business') {
        if (json_decode($value) === null) {
            return new WP_Error('qr_bad_json', 'Schema is not valid JSON.', array('status' => 422));
        }
        $old = qr_get_schema($ref);
        $r = qr_set_schema($ref, $value);
        if (is_wp_error($r)) {
            return $r;
        }
        $id = qr_log($fix_id, $ref, $kind, '', $old, $value);
    } elseif ($kind === 'noindex') {
        if (untrailingslashit(strtok($url, '?#')) === untrailingslashit(home_url('/'))) {
            return new WP_Error('qr_home', 'Query Rocket never noindexes the homepage.', array('status' => 422));
        }
        $r = qr_set_noindex($ref);
        if (is_wp_error($r)) {
            return $r;
        }
        $id = qr_log($fix_id, $ref, 'noindex', $r['slot'], $r['old'], 'noindex');
    } elseif ($kind === 'index') {
        $r = qr_set_index($ref);
        if (is_wp_error($r)) {
            return $r;
        }
        $id = qr_log($fix_id, $ref, 'index', $r['slot'], $r['old'], 'index');
    } elseif ($kind === 'internal_link') {
        if (strpos($ref, 'post:') !== 0) {
            return new WP_Error('qr_unsupported', 'Links can only be added inside posts and pages.', array('status' => 422));
        }
        $dest = esc_url_raw($target);
        if (!$dest || !qr_fetch_url_allowed($dest)) {
            return new WP_Error('qr_link_host', 'Internal links can only point to pages on this site.', array('status' => 422));
        }
        $old = qr_insert_link(intval(substr($ref, 5)), sanitize_text_field($value), $dest);
        if (is_wp_error($old)) {
            return $old;
        }
        $id = qr_log($fix_id, $ref, 'internal_link', $dest, $old, $value);
    } elseif ($kind === 'broken_link' || $kind === 'redirected_link') {
        if (strpos($ref, 'post:') !== 0) {
            return new WP_Error('qr_unsupported', 'Links can only be edited inside posts and pages.', array('status' => 422));
        }
        $post_id = intval(substr($ref, 5));
        $new = $value === 'REMOVE' ? 'REMOVE' : esc_url_raw($value);
        if (qr_builder_contains($post_id, $target)) {
            // Oxygen renders this link from its builder data, not the WordPress content. Changing only the
            // content "works" but never shows on the live page, so the builder data has to change.
            if (!$request->get_param('allow_builder') || !qr_builder_allowed()) {
                return new WP_Error('qr_builder_needed', 'This link is in the page\'s Oxygen builder data. '
                    . 'Changing only the WordPress content wouldn\'t show on the live page. Turn on page builder edits '
                    . '(Settings > Query Rocket here, and on this site\'s WordPress connection screen in Query Rocket), or fix it in Oxygen.',
                    array('status' => 422));
            }
            $b = qr_builder_edit($post_id, 'broken_link', $target, $new);
            if (is_wp_error($b)) {
                return $b;
            }
            $id = qr_log($fix_id, $ref, 'builder', $b['meta_key'], $b['old'], '');
            // Keep WordPress's own copy of the content in step too, when the link is there.
            $old = qr_replace_link($post_id, $target, $new);
            if (!is_wp_error($old)) {
                $id = qr_log($fix_id, $ref, $kind, $target, $old, $value);
            }
        } else {
            // Not in builder data: the link is in the WordPress content (which Oxygen can also show
            // through a Post Content element). Query Rocket checks the live page afterwards either way.
            $old = qr_replace_link($post_id, $target, $new);
            if (is_wp_error($old) && $old->get_error_code() === 'qr_not_found' && $request->get_param('allow_builder')
                && qr_builder_allowed() && qr_builder_data($post_id)) {
                // Last try: the builder may store the link in a form the quick search didn't spot.
                $b = qr_builder_edit($post_id, 'broken_link', $target, $new);
                if (is_wp_error($b)) {
                    return $old;
                }
                $id = qr_log($fix_id, $ref, 'builder', $b['meta_key'], $b['old'], '');
            } elseif (is_wp_error($old)) {
                return $old;
            } else {
                $id = qr_log($fix_id, $ref, $kind, $target, $old, $value);
            }
        }
    } else {
        return new WP_Error('qr_kind', 'Unknown fix type.', array('status' => 400));
    }
    qr_purge($ref);
    return array('ok' => true, 'change_id' => $id, 'object' => $ref);
}

function qr_rest_rollback(WP_REST_Request $request) {
    global $wpdb;
    $id = intval($request->get_param('change_id'));
    $row = $wpdb->get_row($wpdb->prepare("SELECT * FROM {$wpdb->prefix}qr_changes WHERE id = %d", $id));
    if (!$row) {
        return new WP_Error('qr_missing', 'Change not found.', array('status' => 404));
    }
    if ($row->rolled_back) {
        return array('ok' => true, 'already_rolled_back' => true);
    }
    $row->old_value = maybe_unserialize($row->old_value);
    $fields = array('title' => 'title', 'meta_description' => 'description', 'focus_keyword' => 'focus', 'canonical' => 'canonical');
    if (isset($fields[$row->kind])) {
        $now = qr_get_field($row->object_ref, $fields[$row->kind]);
        if ($now !== (string) maybe_unserialize($row->new_value) && $now !== (string) $row->old_value) {
            return new WP_Error('qr_edited', 'Someone changed this after the fix, so it wasn\'t rolled back over their version. Edit it in WordPress if needed.',
                array('status' => 409, 'current' => $now));
        }
        $r = qr_set_field($row->object_ref, $fields[$row->kind], (string) $row->old_value);
    } elseif ($row->kind === 'image_alt') {
        qr_apply_alt($row->target, (string) $row->old_value);
        $r = true;
    } elseif ($row->kind === 'schema_local_business') {
        $r = qr_set_schema($row->object_ref, (string) $row->old_value);
    } elseif ($row->kind === 'builder') {
        update_post_meta(intval(substr($row->object_ref, 5)), $row->target, wp_slash(maybe_unserialize($row->old_value)));
        $r = true;
    } elseif (in_array($row->kind, QR_TECH_KINDS, true)) {
        $r = qr_tech_undo($row);
    } elseif ($row->kind === 'noindex' || $row->kind === 'index') {
        $r = qr_restore_meta($row->target, $row->old_value);
    } elseif ($row->kind === 'broken_link' || $row->kind === 'redirected_link' || $row->kind === 'internal_link') {
        $r = qr_undo_link(intval(substr($row->object_ref, 5)), $row);
    } elseif ($row->kind === 'redirect_301') {
        $map = qr_redirects();
        if ((string) $row->old_value === '') {
            unset($map[$row->target]);
        } else {
            $map[$row->target] = (string) $row->old_value;
        }
        update_option('qr_redirects', $map, true);
        $r = true;
    } else {
        $r = new WP_Error('qr_kind', 'Unknown change type.', array('status' => 400));
    }
    if (is_wp_error($r)) {
        return $r;
    }
    $wpdb->update($wpdb->prefix . 'qr_changes', array('rolled_back' => 1), array('id' => $id));
    // Image alt fixes may also have edited builder data under the same fix: restore that too.
    $siblings = $wpdb->get_results($wpdb->prepare(
        "SELECT * FROM {$wpdb->prefix}qr_changes WHERE fix_id = %s AND kind = 'builder' AND rolled_back = 0 AND id <> %d", $row->fix_id, $id));
    foreach ($siblings as $sib) {
        update_post_meta(intval(substr($sib->object_ref, 5)), $sib->target, wp_slash(maybe_unserialize($sib->old_value)));
        $wpdb->update($wpdb->prefix . 'qr_changes', array('rolled_back' => 1), array('id' => $sib->id));
    }
    qr_purge($row->object_ref);
    return array('ok' => true);
}

/* ------------------------------------------------------------------ crawling from inside the server */
/*
 * The hub asks for one URL at a time and this site fetches it from itself, so firewalls, Cloudflare bot rules,
 * and security plugins that block outside crawlers don't get in the way. Only this site's own addresses can be
 * fetched. Redirects are not followed here: the hub follows them so it can see every hop, the way Google does.
 */

define('QR_FETCH_MAX_BYTES', 5 * 1024 * 1024);

function qr_own_hosts() {
    $hosts = array();
    foreach (array(home_url('/'), site_url('/')) as $u) {
        $h = strtolower((string) wp_parse_url($u, PHP_URL_HOST));
        if ($h) {
            $hosts[] = $h;
            $hosts[] = strpos($h, 'www.') === 0 ? substr($h, 4) : 'www.' . $h;
        }
    }
    return array_unique($hosts);
}

function qr_fetch_url_allowed($url) {
    $p = wp_parse_url($url);
    if (!$p || empty($p['host']) || empty($p['scheme']) || !in_array(strtolower($p['scheme']), array('http', 'https'), true)) {
        return false;
    }
    if (isset($p['user']) || isset($p['pass']) || isset($p['port'])) {
        return false;
    }
    return in_array(strtolower($p['host']), qr_own_hosts(), true);
}

/** Point the request at this server (127.0.0.1) while keeping the real host name, so the CDN is skipped. */
add_action('http_api_curl', function ($handle, $args, $url) {
    if (empty($args['qr_loopback']) || !defined('CURLOPT_RESOLVE')) {
        return;
    }
    $p = wp_parse_url($url);
    if (!$p || empty($p['host'])) {
        return;
    }
    $port = strtolower($p['scheme']) === 'https' ? 443 : 80;
    curl_setopt($handle, CURLOPT_RESOLVE, array($p['host'] . ':' . $port . ':127.0.0.1'));
}, 10, 3);

function qr_fetch_once($url, $user_agent, $loopback) {
    $start = microtime(true);
    $r = wp_remote_get($url, array(
        'timeout' => 25,
        'redirection' => 0,
        'user-agent' => $user_agent,
        'headers' => array('Accept' => 'text/html,application/xhtml+xml,application/xml,text/plain;q=0.9,*/*;q=0.8', 'Cache-Control' => 'no-cache'),
        'limit_response_size' => QR_FETCH_MAX_BYTES,
        // Loopback talks to this same server, whose certificate may be a CDN origin certificate.
        'sslverify' => !$loopback,
        'reject_unsafe_urls' => false,
        'qr_loopback' => $loopback,
    ));
    return array($r, (int) round((microtime(true) - $start) * 1000));
}

function qr_rest_fetch(WP_REST_Request $request) {
    $url = esc_url_raw((string) $request->get_param('url'));
    if (!$url || !qr_fetch_url_allowed($url)) {
        return new WP_Error('qr_fetch_host', 'Query Rocket can only fetch pages on this site.', array('status' => 400));
    }
    $ua = sanitize_text_field((string) $request->get_param('user_agent'));
    if ($ua === '') {
        $ua = 'Mozilla/5.0 (compatible; QueryRocketBot/1.0)';
    }

    // Remember which way works on this server so each fetch doesn't have to try both.
    $mode = get_transient('qr_fetch_mode');
    $order = $mode === 'public' ? array(false, true) : array(true, false);
    $r = null;
    $ms = 0;
    $used = '';
    $errors = array();
    foreach ($order as $loopback) {
        list($r, $ms) = qr_fetch_once($url, $ua, $loopback);
        if (!is_wp_error($r)) {
            $used = $loopback ? 'loopback' : 'public';
            break;
        }
        $errors[] = ($loopback ? 'inside the server: ' : 'over the internet: ') . $r->get_error_message();
    }
    if (is_wp_error($r)) {
        return new WP_Error('qr_fetch_failed', 'This site couldn\'t load its own page (' . implode('; ', $errors) . ').', array('status' => 502));
    }
    if ($mode !== $used) {
        set_transient('qr_fetch_mode', $used, DAY_IN_SECONDS);
    }

    $header = function ($name) use ($r) {
        $v = wp_remote_retrieve_header($r, $name);
        return is_array($v) ? (string) end($v) : (string) $v;
    };
    $status = (int) wp_remote_retrieve_response_code($r);
    $ctype = $header('content-type');
    $location = $header('location');
    if ($location !== '') {
        $location = WP_Http::make_absolute_url($location, $url);
    }
    $body = '';
    if (preg_match('#(html|xml|text/plain)#i', $ctype) || $ctype === '') {
        $body = (string) wp_remote_retrieve_body($r);
    }
    return array(
        'status' => $status,
        'content_type' => $ctype,
        'location' => $location,
        'x_robots_tag' => $header('x-robots-tag'),
        'ms' => $ms,
        'via' => $used,
        'truncated' => strlen($body) >= QR_FETCH_MAX_BYTES,
        // Base64 so pages with odd characters survive the trip as JSON.
        'body_b64' => base64_encode($body),
    );
}

/* ------------------------------------------------------------------ admin screen */

/* ------------------------------------------------------------------ Data Rocket: first-party measurement */

function qr_collect_settings() {
    $c = get_option('qr_collect');
    $c = is_array($c) ? $c : array();
    return array(
        'enabled' => !empty($c['enabled']),
        'consent' => isset($c['consent']) && in_array($c['consent'], array('notice', 'optin', 'off'), true) ? $c['consent'] : 'notice',
        'hub' => isset($c['hub']) ? esc_url_raw($c['hub']) : '',
        'site_id' => isset($c['site_id']) ? intval($c['site_id']) : 0,
        'numbers' => isset($c['numbers']) && is_array($c['numbers']) ? $c['numbers'] : array(),
        'business' => isset($c['business']) ? (string) $c['business'] : '',
    );
}

function qr_clean_number($n) {
    $n = preg_replace('/[^0-9+]/', '', (string) $n);
    return preg_match('/^\+[0-9]{8,15}$/', $n) ? $n : '';
}

function qr_rest_collect_config(WP_REST_Request $request) {
    $p = $request->get_json_params();
    $hub = isset($p['hub']) ? esc_url_raw($p['hub']) : '';
    if ($hub && stripos($hub, 'https://') !== 0 && stripos($hub, 'http://localhost') !== 0) {
        return new WP_Error('qr_hub', 'The hub address must use https.', array('status' => 400));
    }
    update_option('qr_collect', array(
        'enabled' => !empty($p['enabled']),
        'consent' => isset($p['consent']) ? sanitize_key($p['consent']) : 'notice',
        'hub' => $hub,
        'site_id' => isset($p['site_id']) ? intval($p['site_id']) : 0,
        'numbers' => isset($p['numbers']) && is_array($p['numbers']) ? array_filter(array_map('qr_clean_number', array_intersect_key($p['numbers'], array_flip(array('organic', 'ai', 'cpc', 'social', 'email', 'referral', 'direct'))))) : array(),
        'business' => isset($p['business']) ? qr_clean_number($p['business']) : '',
    ), false);
    return array('ok' => true, 'collect' => qr_collect_settings());
}

function qr_client_ip() {
    return isset($_SERVER['REMOTE_ADDR']) ? sanitize_text_field(wp_unslash($_SERVER['REMOTE_ADDR'])) : '';
}

function qr_forward($events, $server) {
    $c = qr_collect_settings();
    $secret = get_option('qr_secret');
    if (!$c['enabled'] || !$c['hub'] || !$c['site_id'] || !$secret || !$events) {
        return;
    }
    $ua = isset($_SERVER['HTTP_USER_AGENT']) ? substr(sanitize_text_field(wp_unslash($_SERVER['HTTP_USER_AGENT'])), 0, 400) : '';
    $body = wp_json_encode(array('events' => array_values($events), 'ua' => $ua, 'server' => (bool) $server));
    $ts = (string) time();
    $sig = hash_hmac('sha256', $ts . "\n" . hash('sha256', $body), $secret);
    wp_remote_post(rtrim($c['hub'], '/') . '/data/collect/', array(
        'blocking' => false, 'timeout' => 2, 'body' => $body,
        'headers' => array('Content-Type' => 'application/json', 'X-QR-Site' => (string) $c['site_id'],
                           'X-QR-Timestamp' => $ts, 'X-QR-Signature' => $sig),
    ));
}

/** Events from the visitor's browser. Checked, trimmed, then passed on to Query Rocket. Never orders. */
function qr_rest_track(WP_REST_Request $request) {
    $c = qr_collect_settings();
    if (!$c['enabled']) {
        return new WP_REST_Response(null, 204);
    }
    $raw = $request->get_body();
    if (strlen($raw) > 32768) {
        return new WP_REST_Response(null, 413);
    }
    $key = 'qr_t_' . md5(qr_client_ip() . '|' . floor(time() / 60));
    $n = (int) get_transient($key);
    if ($n > 120) {
        return new WP_REST_Response(null, 429);
    }
    set_transient($key, $n + 1, 120);
    $data = json_decode($raw, true);
    $list = is_array($data) && isset($data['e']) && is_array($data['e']) ? array_slice($data['e'], 0, 25) : array();
    $allowed = array('pageview', 'call_click', 'email_click', 'directions', 'outbound', 'form', 'identify');
    $events = array();
    foreach ($list as $e) {
        if (!is_array($e) || !isset($e['k']) || !in_array($e['k'], $allowed, true)) {
            continue;
        }
        $events[] = $e;
    }
    qr_forward($events, false);
    return new WP_REST_Response(null, 204);
}

function qr_visitor_id() {
    $v = isset($_COOKIE['qr_vid']) ? sanitize_text_field(wp_unslash($_COOKIE['qr_vid'])) : '';
    return preg_match('/^[A-Za-z0-9_-]{8,48}$/', $v) ? $v : '';
}

function qr_has_consent() {
    $c = qr_collect_settings();
    $choice = isset($_COOKIE['qr_consent']) ? sanitize_key(wp_unslash($_COOKIE['qr_consent'])) : '';
    if ($choice === 'no') {
        return false;
    }
    return $c['consent'] === 'optin' ? $choice === 'yes' : true;
}

/** WooCommerce orders, reported by the shop itself (amounts can't be faked from a browser). */
/** At checkout (classic or block), while the shopper's browser is here: remember who they are on the order. */
function qr_mark_order($order) {
    $order = is_object($order) ? $order : (function_exists('wc_get_order') ? wc_get_order($order) : null);
    if (!$order || $order->get_meta('_qr_checkout')) {
        return;
    }
    $consent = qr_has_consent();
    $vid = $consent ? qr_visitor_id() : '';
    $order->update_meta_data('_qr_checkout', $consent ? 'yes' : 'anonymous');
    if ($vid) {
        $order->update_meta_data('_qr_vid', $vid);
    }
    $order->save();
}
add_action('woocommerce_checkout_order_processed', 'qr_mark_order', 20);
add_action('woocommerce_store_api_checkout_order_processed', 'qr_mark_order', 20);

/** Once the order is paid (or accepted, for cash on delivery): report the sale, one time. */
function qr_report_order($order_id) {
    $order = function_exists('wc_get_order') ? wc_get_order($order_id) : null;
    if (!$order || !$order->get_meta('_qr_checkout') || $order->get_meta('_qr_order_sent') || !qr_collect_settings()['enabled']) {
        return;
    }
    $order->update_meta_data('_qr_order_sent', time());
    $order->save();
    $event = array('k' => 'order', 'v' => (string) $order->get_meta('_qr_vid'), 't' => time() * 1000, 'u' => wc_get_checkout_url(),
                   'val' => (float) $order->get_total(), 'p' => array('order' => (string) $order->get_order_number(),
                   'items' => (string) $order->get_item_count()));
    if ($order->get_meta('_qr_checkout') === 'yes') {
        $event['id'] = array('email' => $order->get_billing_email(), 'phone' => $order->get_billing_phone(),
                             'name' => trim($order->get_billing_first_name() . ' ' . $order->get_billing_last_name()));
    }
    qr_forward(array($event), true);
}
add_action('woocommerce_payment_complete', 'qr_report_order', 20);
add_action('woocommerce_order_status_processing', 'qr_report_order', 20);
add_action('woocommerce_order_status_completed', 'qr_report_order', 20);

add_action('wp_footer', function () {
    $c = qr_collect_settings();
    if (!$c['enabled'] || is_admin() || current_user_can('edit_posts') || is_feed() || is_preview()) {
        return; // staff browsing their own site aren't counted
    }
    $cfg = array('url' => rest_url(QR_NS . '/t'), 'consent' => $c['consent'], 'numbers' => (object) $c['numbers'], 'business' => $c['business'],
                 'text' => apply_filters('qr_consent_text', __('This site measures visits to improve what it offers.', 'query-rocket')),
                 'ask' => apply_filters('qr_consent_ask', __('May this site remember your visits?', 'query-rocket')));
    ?>
<script id="qr-measure">
(function(w,d,C){
  if(!w.JSON||!d.querySelector)return;
  var ls=function(s,k,v){try{if(v===undefined)return s.getItem(k);s.setItem(k,v);}catch(e){}return null;};
  var L=w.localStorage,S=w.sessionStorage;
  function ck(n){var m=d.cookie.match('(?:^|; )'+n+'=([^;]*)');return m?decodeURIComponent(m[1]):'';}
  function setck(n,v,days){d.cookie=n+'='+encodeURIComponent(v)+'; max-age='+(days*86400)+'; path=/; SameSite=Lax'+(location.protocol==='https:'?'; Secure':'');}
  function rid(){var a=new Uint8Array(16),s='';(w.crypto||w.msCrypto).getRandomValues(a);for(var i=0;i<a.length;i++)s+=('0'+a[i].toString(36)).slice(-2);return s;}
  var choice=ck('qr_consent');
  function allowed(){if(choice==='no')return false;if(C.consent==='optin')return choice==='yes';if(C.consent==='off'&&w.qrConsent===false)return false;return true;}
  var gpc=!!navigator.globalPrivacyControl;
  function vid(){
    if(allowed()){var v=ck('qr_vid')||ls(L,'qr_vid');if(!/^[A-Za-z0-9_-]{8,48}$/.test(v||''))v=rid();setck('qr_vid',v,395);ls(L,'qr_vid',v);return v;}
    var a=ls(S,'qr_avid');if(!a){a='a_'+rid();ls(S,'qr_avid',a);}return a;
  }
  function sid(){var now=Date.now(),s=ls(S,'qr_sid'),t=+(ls(S,'qr_sat')||0);if(!s||now-t>1800000)s=rid().slice(0,20);ls(S,'qr_sid',s);ls(S,'qr_sat',String(now));return s;}
  function send(ev){
    ev.v=vid();ev.s=sid();ev.t=Date.now();if(gpc)ev.gpc=1;
    var body=JSON.stringify({e:[ev]});
    try{if(navigator.sendBeacon&&navigator.sendBeacon(C.url,new Blob([body],{type:'text/plain'})))return;}catch(e){}
    try{fetch(C.url,{method:'POST',body:body,keepalive:true,credentials:'same-origin',headers:{'Content-Type':'text/plain'}});}catch(e){}
  }
  w.qrTrack=function(kind,props){send({k:kind,u:location.href,p:props||{}});};
  function medium(){
    var m=ls(S,'qr_med');if(m)return m;
    var q=location.search,h='',mm;try{h=d.referrer?new URL(d.referrer).hostname:'';}catch(e){}
    if((mm=q.match(/[?&]utm_medium=([^&]+)/i))){mm=decodeURIComponent(mm[1]).toLowerCase();m=/cpc|ppc|paid/.test(mm)?'cpc':/mail/.test(mm)?'email':/social/.test(mm)?'social':'referral';}
    else if(/[?&]utm_source=(chatgpt|perplexity|gemini|copilot|claude)/i.test(q))m='ai';
    else if(/[?&](gclid|gbraid|wbraid|msclkid)=/i.test(q))m='cpc';
    else if(!h||h===location.hostname)m='direct';
    else if(/chatgpt\.com|openai\.com|perplexity\.ai|gemini\.google|copilot\.microsoft|claude\.ai/.test(h))m='ai';
    else if(/(^|\.)google\.|bing\.com|duckduckgo|yahoo\.|ecosia|brave\.com/.test(h))m='organic';
    else if(/facebook|instagram|linkedin|(^|\.)t\.co$|(^|\.)x\.com$|pinterest|youtube|reddit|nextdoor|tiktok/.test(h))m='social';
    else m='referral';
    ls(S,'qr_med',m);if(allowed()&&!ls(L,'qr_med1'))ls(L,'qr_med1',m);return m;
  }
  function swapNumbers(){
    var N=C.numbers||{},B=(C.business||'').replace(/\D/g,'').slice(-10);if(!B||B.length<10)return;
    var med=medium(),first=allowed()?(ls(L,'qr_med1')||med):med,T=N[first]||N.direct;if(!T)return;
    var td=T.replace(/\D/g,'').slice(-10),pretty='('+td.slice(0,3)+') '+td.slice(3,6)+'-'+td.slice(6);
    var as=d.querySelectorAll('a[href^="tel:"]');
    for(var i=0;i<as.length;i++){if(as[i].getAttribute('href').replace(/\D/g,'').slice(-10)===B)as[i].setAttribute('href','tel:'+T);}
    var re=new RegExp('(\\+?1[\\s.-]?)?\\(?'+B.slice(0,3)+'\\)?[\\s.-]?'+B.slice(3,6)+'[\\s.-]?'+B.slice(6),'g');
    var walk=d.createTreeWalker(d.body,4,null),n,list=[];while((n=walk.nextNode())){re.lastIndex=0;if(re.test(n.nodeValue))list.push(n);}re.lastIndex=0;
    for(var j=0;j<list.length;j++){var p=list[j].parentNode;if(p&&/SCRIPT|STYLE|TEXTAREA/.test(p.nodeName))continue;list[j].nodeValue=list[j].nodeValue.replace(re,pretty);}
  }
  try{swapNumbers();}catch(e){}
  send({k:'pageview',u:location.href,r:d.referrer,ti:d.title});
  d.addEventListener('click',function(e){
    var a=e.target&&e.target.closest?e.target.closest('a[href]'):null;if(!a)return;
    var h=a.getAttribute('href')||'';
    if(/^tel:/i.test(h))send({k:'call_click',u:location.href});
    else if(/^mailto:/i.test(h))send({k:'email_click',u:location.href});
    else if(/google\.[a-z.]+\/maps|maps\.google\.|maps\.apple\.com|goo\.gl\/maps|maps\.app\.goo\.gl/i.test(h))send({k:'directions',u:location.href});
    else if(a.host&&a.host!==location.host&&/^https?:/i.test(a.href))send({k:'outbound',u:location.href,p:{to:a.hostname}});
  },true);
  d.addEventListener('submit',function(e){
    var f=e.target;if(!f||!f.querySelectorAll)return;
    if(f.querySelector('input[type=password]')||f.getAttribute('role')==='search'||(f.querySelectorAll('input:not([type=hidden])').length===1&&f.querySelector('input[type=search],input[name=s]')))return;
    var ev={k:'form',u:location.href,p:{form:(f.getAttribute('id')||f.getAttribute('name')||'').slice(0,60)}};
    var oc=f.querySelectorAll('input[type=checkbox]');for(var c=0;c<oc.length;c++){if(oc[c].checked&&/subscribe|newsletter|opt.?in|marketing|email.?me|consent/i.test((oc[c].name||'')+' '+(oc[c].id||''))){ev.p.optin='1';}}
    if(allowed()){
      var id={},ins=f.querySelectorAll('input,textarea');
      for(var i=0;i<ins.length;i++){var el=ins[i],n=((el.name||'')+' '+(el.id||'')+' '+(el.getAttribute('autocomplete')||'')).toLowerCase(),t=(el.type||'').toLowerCase(),v=(el.value||'').trim();
        if(!v||t==='hidden'||t==='password')continue;
        if(!id.email&&(t==='email'||/e-?mail/.test(n))&&v.indexOf('@')>0)id.email=v.slice(0,254);
        else if(!id.phone&&(t==='tel'||/phone|tel\b|mobile/.test(n)))id.phone=v.slice(0,40);
        else if(!id.name&&/(^|[\s_-])(your-)?(first-?)?name|given-name|full-?name/.test(n)&&!/company|business|user/.test(n))id.name=v.slice(0,120);
        else if(!id.message&&el.tagName==='TEXTAREA')id.message=v.slice(0,1000);}
      if(id.email||id.phone)ev.id=id;
    }
    send(ev);
  },true);
  if((C.consent==='notice'||C.consent==='optin')&&!choice){
    var bar=d.createElement('div');bar.setAttribute('role','region');bar.setAttribute('aria-label','Privacy');
    bar.style.cssText='position:fixed;left:12px;right:12px;bottom:12px;z-index:99999;max-width:560px;margin:0 auto;background:#fff;color:#222;border:1px solid #ddd;border-radius:10px;box-shadow:0 6px 24px rgba(0,0,0,.12);padding:12px 14px;font:14px/1.4 system-ui,sans-serif;display:flex;gap:10px;align-items:center;flex-wrap:wrap';
    var txt=d.createElement('span');txt.style.flex='1';txt.textContent=C.consent==='optin'?C.ask:C.text;bar.appendChild(txt);
    function btn(label,val,strong){var b=d.createElement('button');b.type='button';b.textContent=label;b.style.cssText='border:1px solid #ccc;border-radius:6px;padding:6px 12px;cursor:pointer;background:'+(strong?'#222;color:#fff':'#fff;color:#222');
      b.onclick=function(){choice=val;setck('qr_consent',val,395);if(val==='no'){setck('qr_vid','',-1);try{L.removeItem('qr_vid');}catch(e){}}bar.remove();};bar.appendChild(b);}
    btn(C.consent==='optin'?'Yes':'OK','yes',true);btn('No thanks','no',false);
    (d.body||d.documentElement).appendChild(bar);
  }
})(window,document,<?php echo wp_json_encode($cfg); ?>);
</script>
    <?php
}, 50);

add_action('admin_menu', function () {
    add_options_page('Query Rocket', 'Query Rocket', 'manage_options', 'query-rocket', 'qr_admin_page');
});

add_action('admin_post_qr_builder', function () {
    if (!current_user_can('manage_options') || !check_admin_referer('qr_builder')) {
        wp_die('Not allowed.');
    }
    update_option('qr_allow_builder', !empty($_POST['allow_builder']), false);
    wp_safe_redirect(admin_url('options-general.php?page=query-rocket&saved=1'));
    exit;
});

add_action('admin_post_qr_regenerate', function () {
    if (!current_user_can('manage_options') || !check_admin_referer('qr_regenerate')) {
        wp_die('Not allowed.');
    }
    update_option('qr_secret', wp_generate_password(48, false, false), false);
    delete_option('qr_update_hub');
    wp_safe_redirect(admin_url('options-general.php?page=query-rocket&regenerated=1'));
    exit;
});

function qr_admin_page() {
    global $wpdb;
    if (!current_user_can('manage_options')) {
        return;
    }
    $secret = get_option('qr_secret');
    $rows = $wpdb->get_results("SELECT * FROM {$wpdb->prefix}qr_changes ORDER BY id DESC LIMIT 50");
    $labels = array('rankmath' => 'Rank Math', 'yoast' => 'Yoast', 'none' => 'None (Query Rocket manages titles and descriptions)');
    ?>
    <div class="wrap">
        <h1>Query Rocket Connector</h1>
        <?php if (isset($_GET['regenerated'])) : ?><div class="notice notice-success"><p>New key created. Paste it into Query Rocket; the old key no longer works.</p></div><?php endif; ?>
        <p>Paste this site address and connection key into the site's <strong>WordPress connection</strong> screen in Query Rocket.</p>
        <table class="form-table" role="presentation">
            <tr><th>Site address</th><td><code><?php echo esc_html(home_url('/')); ?></code></td></tr>
            <tr><th>Connection key</th><td><input type="text" readonly class="regular-text code" style="width:32em" value="<?php echo esc_attr($secret); ?>" onclick="this.select()"></td></tr>
            <tr><th>SEO plugin</th><td><?php echo esc_html($labels[qr_seo_plugin()]); ?></td></tr>
        </table>
        <form method="post" action="<?php echo esc_url(admin_url('admin-post.php')); ?>" onsubmit="return confirm('Create a new key? Query Rocket will stop working on this site until you paste the new key in.');">
            <input type="hidden" name="action" value="qr_regenerate"><?php wp_nonce_field('qr_regenerate'); ?>
            <?php submit_button('Create a new key', 'secondary', 'submit', false); ?>
        </form>
        <h2 style="margin-top:2em">Plugin updates</h2>
        <?php if (qr_update_hub()) : ?>
            <p>New versions come from <code><?php echo esc_html(qr_update_hub()); ?></code> and show up under Plugins like any other update. Installed: <?php echo esc_html(QR_VERSION); ?>.</p>
            <p><a class="button button-secondary" href="<?php echo esc_url(self_admin_url('update-core.php?force-check=1')); ?>">Check for updates</a></p>
        <?php else : ?>
            <p>Starts as soon as this site is connected in Query Rocket (press Test connection there).</p>
        <?php endif; ?>
        <h2 style="margin-top:2em">Measuring visits (Data Rocket)</h2>
        <?php $qc = qr_collect_settings(); ?>
        <p><?php echo $qc['enabled'] ? 'On. Consent: ' . esc_html($qc['consent']) . '. Turned on and off from Query Rocket.' : 'Off. Turned on from Query Rocket (Data → Setup).'; ?></p>
        <p class="description">Logged-in editors are never counted. Visitors who choose "No thanks" are not remembered.</p>
        <h2 style="margin-top:2em">Page builder edits</h2>
        <form method="post" action="<?php echo esc_url(admin_url('admin-post.php')); ?>">
            <input type="hidden" name="action" value="qr_builder"><?php wp_nonce_field('qr_builder'); ?>
            <label><input type="checkbox" name="allow_builder" value="1" <?php checked(qr_builder_allowed()); ?>>
            Allow Query Rocket to edit image alt text and links inside Oxygen page builder data</label>
            <p class="description">Also needs to be turned on for this site in Query Rocket. The page's full builder data is backed up before every edit, and rollback restores it exactly.</p>
            <?php submit_button('Save', 'secondary', 'submit', false); ?>
        </form>
        <h2 style="margin-top:2em">Recent changes</h2>
        <p>Every change Query Rocket makes is logged here with the previous value. Roll back from the Query Rocket dashboard.</p>
        <table class="widefat striped">
            <thead><tr><th>When (UTC)</th><th>Type</th><th>Where</th><th>Before</th><th>After</th><th>Status</th></tr></thead>
            <tbody>
            <?php if (!$rows) : ?><tr><td colspan="6">No changes yet.</td></tr><?php endif; ?>
            <?php foreach ($rows as $r) : ?>
                <tr>
                    <td><?php echo esc_html($r->created_at); ?></td>
                    <td><?php echo esc_html($r->kind); ?></td>
                    <td><?php echo esc_html($r->object_ref . ($r->target ? ' ' . $r->target : '')); ?></td>
                    <td><?php echo $r->kind === 'builder' ? 'Page builder data (backed up)' : esc_html(wp_trim_words(wp_strip_all_tags((string) maybe_unserialize($r->old_value)), 14)); ?></td>
                    <td><?php echo $r->kind === 'builder' ? '' : esc_html(wp_trim_words(wp_strip_all_tags((string) maybe_unserialize($r->new_value)), 14)); ?></td>
                    <td><?php echo $r->rolled_back ? 'Rolled back' : 'Live'; ?></td>
                </tr>
            <?php endforeach; ?>
            </tbody>
        </table>
    </div>
    <?php
}
