package com.wulfnet.enchanting2.mixin;

import com.wulfnet.enchanting2.elytra.GlideSpeed;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.projectile.FireworkRocketEntity;
import net.minecraft.world.phys.Vec3;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
//? if >=26.4 {
/*import com.llamalad7.mixinextras.injector.wrapoperation.Operation;
import com.llamalad7.mixinextras.injector.wrapoperation.WrapOperation;
*///?} else {
import org.spongepowered.asm.mixin.Shadow;
import org.spongepowered.asm.mixin.injection.ModifyArg;
//?}

/** Phase 10cGA, Speed: a rocket boosting a gliding flyer pulls it k times as fast (both sides, like the boost). */
@Mixin(FireworkRocketEntity.class)
abstract class FireworkRocketEntityMixin {
	/**
	 * 26.4's rocket pushes its flyer with {@code addDeltaMovement(dx, dy, dz)}, the same push as a change instead of
	 * the new velocity (javap 26.4); Speed's extra pull is additive, so it goes onto the change.
	 */
	//? if >=26.4 {
	/*@WrapOperation(method = "tick", at = @At(value = "INVOKE",
			target = "Lnet/minecraft/world/entity/LivingEntity;addDeltaMovement(DDD)V"))
	private void enchanting2$speed(LivingEntity flyer, double dx, double dy, double dz, Operation<Void> original) {
		Vec3 pull = GlideSpeed.rocketPull(flyer);
		original.call(flyer, dx + pull.x, dy + pull.y, dz + pull.z);
	}
	*///?} else {
	@Shadow
	private LivingEntity attachedToEntity;

	@ModifyArg(method = "tick", at = @At(value = "INVOKE",
			target = "Lnet/minecraft/world/entity/LivingEntity;setDeltaMovement(Lnet/minecraft/world/phys/Vec3;)V"))
	private Vec3 enchanting2$speed(Vec3 boosted) {
		return attachedToEntity == null ? boosted : GlideSpeed.rocketBoost(attachedToEntity, boosted);
	}
	//?}
}
