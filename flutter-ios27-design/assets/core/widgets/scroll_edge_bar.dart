import 'dart:ui' show ImageFilter;
import 'package:flutter/cupertino.dart';

/// iOS 27's scroll edge under the navigation bar: a lightly blurred strip,
/// white or near black, that fades in with a hairline as content scrolls
/// under it, keeping the inline title legible. The numbers come from a
/// native list on iOS 27.0. With Increase Contrast on (Flutter doesn't
/// report Reduce Transparency) the strip is opaque.
class ScrollEdgeBar extends StatelessWidget {
  /// 0 while content rests below the bar, 1 once it runs underneath.
  final double progress;

  /// `AppLayout.scrollEdgeHeight`: a little past the bar's buttons.
  final double height;

  const ScrollEdgeBar({
    super.key,
    required this.progress,
    required this.height,
  });

  static const _tint = CupertinoDynamicColor.withBrightness(
    color: Color(0xFFFFFFFF),
    darkColor: Color(0xFF101010),
  );
  static const _hairline = CupertinoDynamicColor.withBrightness(
    color: Color(0x1A000000),
    darkColor: Color(0x1AFFFFFF),
  );

  @override
  Widget build(BuildContext context) {
    if (progress <= 0) return const SizedBox.shrink();
    final t = progress.clamp(0.0, 1.0);
    final tint = _tint.resolveFrom(context);
    final hairline = _hairline.resolveFrom(context);
    final opaque = MediaQuery.highContrastOf(context);

    final strip = Container(
      height: height,
      decoration: BoxDecoration(
        color: tint.withValues(alpha: (opaque ? 1 : 0.75) * t),
        border: Border(
          bottom: BorderSide(
            color: hairline.withValues(alpha: hairline.a * t),
            width: 1 / MediaQuery.devicePixelRatioOf(context),
          ),
        ),
      ),
    );

    return IgnorePointer(
      child: opaque
          ? strip
          : ClipRect(
              child: BackdropFilter(
                filter: ImageFilter.blur(sigmaX: 5 * t, sigmaY: 5 * t),
                child: strip,
              ),
            ),
    );
  }
}
