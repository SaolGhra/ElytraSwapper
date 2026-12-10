package com.saolghra.elytraswapper;

// Verification seam for the in-game check (ci/verify/swap_ingame.sh), compiled ONLY into
// verification builds (-Pelytra.verify=true). Released jars contain neither this class nor the
// call to it. Line comments only: Stonecutter comments this whole file out for release builds, and a
// block comment inside it would end that early.
//
// With ELYTRA_VERIFY_SWAP set, a few seconds after the player is in the world it:
//   1. logs whether the swap keybind is registered with the game (the loader entrypoint's job),
//   2. runs the swap exactly as a key press does (InventoryUtils.swapChestplate), unless the value is
//      "control" (the negative control, which must leave the chestplate worn),
//   3. waits for the server to send the chest slot back,
//   4. saves the player on the integrated server and quits the game.
// The harness then reads the saved player from the world and asserts what is worn.
//? if verify {
/*import java.util.Arrays;

import net.minecraft.client.Minecraft;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.item.ItemStack;

public final class ElytraSwapperVerifyHook {
    private static final String MODE = System.getenv("ELYTRA_VERIFY_SWAP");
    // Client ticks (20 a second) in the world before acting, so chunks and the inventory are synced.
    private static final int SETTLE_TICKS = 100;
    private static final int MIN_WAIT_TICKS = 40;
    private static final int SYNC_TIMEOUT_TICKS = 200;

    private static int ticks;
    private static int swappedAt = -1;
    private static boolean saveQueued;
    private static boolean stopping;
    private static volatile boolean saved;

    private ElytraSwapperVerifyHook() {
    }

    // Called from ElytraSwapper.handleClientTick, only while a player exists.
    static void onClientTick(Minecraft client) {
        if (MODE == null || MODE.isEmpty() || stopping) {
            return;
        }
        if (++ticks < SETTLE_TICKS) {
            return;
        }
        boolean control = "control".equals(MODE);
        if (swappedAt < 0) {
            log("keybind registered: " + Arrays.asList(client.options.keyMappings).contains(ElytraSwapper.SWAP_KEY));
            log("chest before: " + describe(client.player.getItemBySlot(EquipmentSlot.CHEST)));
            if (control) {
                log("control run: not swapping");
            } else {
                InventoryUtils.swapChestplate(client);
                log("swap sent");
            }
            swappedAt = ticks;
            return;
        }
        if (!saveQueued) {
            int waited = ticks - swappedAt;
            boolean wearing = InventoryUtils.isElytra(client.player.getItemBySlot(EquipmentSlot.CHEST));
            if (waited < MIN_WAIT_TICKS || (!control && !wearing && waited < SYNC_TIMEOUT_TICKS)) {
                return;
            }
            log("chest after: " + describe(client.player.getItemBySlot(EquipmentSlot.CHEST)));
            var server = client.getSingleplayerServer();
            if (server == null) {
                log("no integrated server; quitting unsaved");
                stopping = true;
                client.stop();
                return;
            }
            saveQueued = true;
            server.execute(() -> {
                server.getPlayerList().saveAll();
                log("player saved");
                saved = true;
            });
            return;
        }
        if (saved) {
            log("done, quitting");
            stopping = true;
            client.stop();
        }
    }

    private static String describe(ItemStack stack) {
        if (stack.isEmpty()) {
            return "empty";
        }
        return InventoryUtils.isElytra(stack) ? "elytra" : InventoryUtils.isChestplate(stack) ? "chestplate" : "other";
    }

    private static void log(String message) {
        System.out.println("[elytraswapper verify] " + message);
    }
}
*///?}
