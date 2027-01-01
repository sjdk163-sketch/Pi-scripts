<?php
/**
 * Importeert producten uit producten.json (gemaakt door webshop_import.py op de Pi 5)
 * in WooCommerce. Draait op de webshop-Pi als www-data:
 *   sudo -u www-data php webshop_import.php /var/tmp/webshop_import/producten.json
 *
 * - Product wordt gevonden op SKU (= nr uit de spreadsheet): bijwerken, nooit dubbel.
 * - Foto's worden alleen opnieuw geüpload als de inhoud (sha1) veranderd is.
 * - Producten die niet in de json staan blijven ongemoeid.
 * Uitvoer: één JSON-regel per product op stdout.
 */
if (php_sapi_name() !== 'cli') { exit(1); }
$json = $argv[1] ?? '';
if (!is_readable($json)) { fwrite(STDERR, "json niet leesbaar: $json\n"); exit(2); }
$basis = dirname($json);

define('WP_USE_THEMES', false);
require '/var/www/html/wp-load.php';
require_once ABSPATH . 'wp-admin/includes/image.php';
require_once ABSPATH . 'wp-admin/includes/file.php';
require_once ABSPATH . 'wp-admin/includes/media.php';
wp_set_current_user(1);

function foto_id(string $pad, string $sha, string $titel): int {
    $bestaand = get_posts(['post_type' => 'attachment', 'post_status' => 'inherit', 'numberposts' => 1,
        'fields' => 'ids', 'meta_key' => '_webshop_sha1', 'meta_value' => $sha]);
    if ($bestaand) { return (int)$bestaand[0]; }
    $tmp = wp_tempnam(basename($pad));
    copy($pad, $tmp);
    $id = media_handle_sideload(['name' => basename($pad), 'tmp_name' => $tmp], 0, $titel);
    if (is_wp_error($id)) { @unlink($tmp); throw new Exception('foto ' . basename($pad) . ': ' . $id->get_error_message()); }
    update_post_meta($id, '_webshop_sha1', $sha);
    update_post_meta($id, '_wp_attachment_image_alt', $titel);
    return (int)$id;
}

function categorie_ids(array $namen): array {
    $ids = [];
    foreach ($namen as $naam) {
        $t = term_exists($naam, 'product_cat');
        if (!$t) { $t = wp_insert_term($naam, 'product_cat'); }
        if (!is_wp_error($t)) { $ids[] = (int)$t['term_id']; }
    }
    return $ids;
}

$data = json_decode(file_get_contents($json), true);
$status_map = ['concept' => 'draft', 'live' => 'publish', 'verborgen' => 'private'];
$fout = 0;
foreach ($data['producten'] as $p) {
    try {
        $id = wc_get_product_id_by_sku($p['sku']);
        $nieuw = !$id;
        $prod = $nieuw ? new WC_Product_Simple() : wc_get_product($id);
        $prod->set_sku($p['sku']);
        $prod->set_name($p['naam']);
        $prod->set_regular_price((string)$p['prijs']);
        $prod->set_sale_price($p['aanbieding'] === null ? '' : (string)$p['aanbieding']);
        $prod->set_short_description($p['korte_tekst']);
        $prod->set_description($p['lange_tekst']);
        // Status en voorraad alleen overnemen als ze in de spreadsheet gewijzigd zijn sinds de vorige
        // import (of bij een nieuw product). Anders blijven verkopen en het automatisch verbergen
        // van uitverkochte unieke planten (mu-plugin webshop-uitverkocht.php) staan.
        $vrd_sheet = $p['voorraad'] === null ? '' : (string)(int)$p['voorraad'];
        $status_gewijzigd = $nieuw || $prod->get_meta('_webshop_sheet_status') !== $p['status'];
        $voorraad_gewijzigd = $nieuw || $prod->get_meta('_webshop_sheet_voorraad') !== $vrd_sheet
            || $prod->get_meta('_webshop_sheet_type') !== $p['type'];
        if ($status_gewijzigd) { $prod->set_status($status_map[$p['status']] ?? 'draft'); }
        $prod->set_weight($p['gewicht'] === null ? '' : (string)$p['gewicht']);
        $prod->set_height($p['hoogte'] === null ? '' : (string)$p['hoogte']);
        $prod->set_category_ids(categorie_ids($p['categorieen']));
        $prod->set_sold_individually($p['type'] === 'uniek');
        if (!$voorraad_gewijzigd) {
            // niets: voorraad in de shop is leidend
        } elseif ($p['type'] === 'uniek') {
            $prod->set_manage_stock(true);
            $prod->set_stock_quantity((int)$p['voorraad']);
        } elseif ($p['voorraad'] !== null) {
            $prod->set_manage_stock(true);
            $prod->set_stock_quantity((int)$p['voorraad']);
        } else {
            $prod->set_manage_stock(false);
            $prod->set_stock_status('instock');
        }
        $prod->update_meta_data('_webshop_pot_cm', $p['pot'] === null ? '' : (string)$p['pot']);
        $foto_ids = [];
        foreach ($p['fotos'] as $f) { $foto_ids[] = foto_id("$basis/" . $f['bestand'], $f['sha1'], $p['naam']); }
        if ($foto_ids) {
            $prod->set_image_id($foto_ids[0]);
            $prod->set_gallery_image_ids(array_slice($foto_ids, 1));
        }
        $pid = $prod->save();
        $prod = wc_get_product($pid);
        $terug_status = array_search($prod->get_status(), $status_map) ?: 'concept';
        $terug_vrd = $prod->managing_stock() ? (string)(int)$prod->get_stock_quantity() : '';
        // onthoud wat er nu (terug) in de spreadsheet komt te staan
        $prod->update_meta_data('_webshop_sheet_status', $terug_status);
        $prod->update_meta_data('_webshop_sheet_voorraad', $terug_vrd);
        $prod->update_meta_data('_webshop_sheet_type', $p['type']);
        $prod->save_meta_data();
        foreach ($foto_ids as $fid) { if (!wp_get_post_parent_id($fid)) { wp_update_post(['ID' => $fid, 'post_parent' => $pid]); } }
        echo json_encode(['sku' => $p['sku'], 'id' => $pid, 'nieuw' => $nieuw, 'status' => $prod->get_status(),
            'sheet_status' => $terug_status, 'sheet_voorraad' => $terug_vrd === '' ? null : (int)$terug_vrd,
            'status_overgenomen' => $status_gewijzigd, 'voorraad_overgenomen' => $voorraad_gewijzigd,
            'fotos' => count($foto_ids), 'link' => get_permalink($pid)]) . "\n";
    } catch (Throwable $e) {
        $fout++;
        echo json_encode(['sku' => $p['sku'], 'fout' => $e->getMessage()]) . "\n";
    }
}
exit($fout ? 3 : 0);
