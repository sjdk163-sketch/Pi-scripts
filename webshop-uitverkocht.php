<?php
/**
 * Plugin Name: Webshop – uitverkochte unieke planten verbergen
 * Description: Onthoudt wanneer een product uitverkocht raakt. Unieke planten ("sold individually")
 *              die 30 dagen uitverkocht zijn, worden dagelijks op privé (verborgen) gezet.
 *              Batches blijven staan. Bron: /home/pi/scripts/webshop-uitverkocht.php op de Pi 5.
 */
if (!defined('ABSPATH')) { exit; }

const WEBSHOP_UITVERKOCHT_DAGEN = 30;

add_action('woocommerce_product_set_stock_status', function ($id, $status, $product) {
    if ($status === 'outofstock') {
        if (!get_post_meta($id, '_webshop_uitverkocht_op', true)) {
            update_post_meta($id, '_webshop_uitverkocht_op', time());
        }
    } else {
        delete_post_meta($id, '_webshop_uitverkocht_op');
    }
}, 10, 3);

add_action('init', function () {
    if (!wp_next_scheduled('webshop_verberg_uitverkocht')) {
        wp_schedule_event(time() + 300, 'daily', 'webshop_verberg_uitverkocht');
    }
});

add_action('webshop_verberg_uitverkocht', 'webshop_verberg_uitverkocht');
function webshop_verberg_uitverkocht($statussen = ['publish']) {  // argument alleen voor tests
    if (!function_exists('wc_get_products')) { return []; }
    $grens = time() - WEBSHOP_UITVERKOCHT_DAGEN * DAY_IN_SECONDS;
    $ids = get_posts(['post_type' => 'product', 'post_status' => $statussen, 'fields' => 'ids', 'numberposts' => -1,
        'meta_query' => [['key' => '_webshop_uitverkocht_op', 'value' => $grens, 'compare' => '<', 'type' => 'NUMERIC']]]);
    $verborgen = [];
    foreach ($ids as $id) {
        $p = wc_get_product($id);
        if ($p && $p->get_sold_individually() && $p->get_stock_status() === 'outofstock') {
            $p->set_status('private');
            $p->save();
            $verborgen[] = $p->get_sku() ?: $id;
        }
    }
    if ($verborgen) { error_log('webshop-uitverkocht: verborgen ' . implode(', ', $verborgen)); }
    return $verborgen;
}
