import 'package:flutter/cupertino.dart';
import '../theme/app_colors.dart';

/// The calm backdrop the glass bars refract: the grouped background with a
/// soft wash of [tint] across the top, shading towards [glow] on the trailing
/// side, that is gone a third of the way down, as in Health's Summary. The
/// content below sits on the plain background. The tint cross-fades when it
/// changes, e.g. from idle to working; with Reduce Motion on it switches at
/// once.
class AppBackground extends StatelessWidget {
  final Color tint;
  final Color glow;

  /// 0 = plain grouped background, 1 = full wash.
  final double intensity;

  const AppBackground({
    super.key,
    required this.tint,
    this.glow = AppColors.indigo,
    this.intensity = 1,
  });

  /// How far down the screen the wash reaches.
  static const _reach = 0.38;

  @override
  Widget build(BuildContext context) {
    final base = CupertinoColors.systemGroupedBackground.resolveFrom(context);
    final accent = CupertinoDynamicColor.resolve(glow, context);

    return ColoredBox(
      color: base,
      child: TweenAnimationBuilder<Color?>(
        tween: ColorTween(end: CupertinoDynamicColor.resolve(tint, context)),
        duration: MediaQuery.disableAnimationsOf(context)
            ? Duration.zero
            : const Duration(milliseconds: 900),
        curve: Curves.easeInOut,
        builder: (context, color, _) {
          final wash = 0.30 * intensity;
          return Align(
            alignment: Alignment.topCenter,
            child: FractionallySizedBox(
              widthFactor: 1,
              heightFactor: _reach,
              child: DecoratedBox(
                // The tint from the leading corner, a little of a second hue
                // towards the trailing one…
                decoration: BoxDecoration(
                  gradient: LinearGradient(
                    begin: AlignmentDirectional.topStart,
                    end: AlignmentDirectional.topEnd,
                    colors: [
                      color!.withValues(alpha: wash),
                      Color.lerp(color, accent, 0.6)!.withValues(alpha: wash * 0.7),
                    ],
                  ),
                ),
                // …both fading into the plain background.
                child: DecoratedBox(
                  decoration: BoxDecoration(
                    gradient: LinearGradient(
                      begin: Alignment.topCenter,
                      end: Alignment.bottomCenter,
                      stops: const [0, 0.35, 0.7, 1],
                      colors: [
                        base.withValues(alpha: 0),
                        base.withValues(alpha: 0.3),
                        base.withValues(alpha: 0.78),
                        base,
                      ],
                    ),
                  ),
                ),
              ),
            ),
          );
        },
      ),
    );
  }
}
