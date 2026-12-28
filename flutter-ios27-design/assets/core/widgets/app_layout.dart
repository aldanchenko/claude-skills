import 'dart:math' as math;
import 'package:flutter/widgets.dart';

/// Shared spacing for tab screens laid out under the floating glass bars.
class AppLayout {
  AppLayout._();

  /// Content stops growing past this width on iPad and macOS.
  static const maxContentWidth = 640.0;

  /// Height of the glass navigation bar below the status bar.
  static const navBarHeight = 44.0;

  /// Height of the floating glass tab bar capsule, as on iOS 27.
  static const tabBarHeight = 62.0;

  /// The width iOS gives one tab of the floating bar.
  static const tabWidth = 89.0;

  /// The least the floating tab bar keeps clear of the screen's sides.
  static const tabBarMargin = 21.0;

  /// Horizontal margin that centers content in [maxContentWidth].
  static double gutter(BuildContext context) {
    final width = MediaQuery.sizeOf(context).width;
    return math.max(16.0, (width - maxContentWidth) / 2);
  }

  /// Side padding of the floating tab bar. iOS doesn't stretch a bar across
  /// the screen: it is as wide as its [tabs] need and centered, so two or
  /// three tabs make a compact capsule (Health, Fitness) and only four or
  /// more reach the margins.
  static double tabBarPadding(BuildContext context, {required int tabs}) {
    final width = MediaQuery.sizeOf(context).width;
    final bar = math.min(tabs * tabWidth + 8, width - 2 * tabBarMargin);
    return (width - bar) / 2;
  }

  /// Space the scroll content leaves for the navigation bar.
  static double topInset(BuildContext context) =>
      MediaQuery.paddingOf(context).top + navBarHeight;

  /// Height of the `ScrollEdgeBar`: 10 pt past the navigation bar's buttons.
  static double scrollEdgeHeight(BuildContext context) => topInset(context) + 10;

  /// Space the scroll content leaves for the floating tab bar.
  static double bottomInset(BuildContext context) =>
      math.max(MediaQuery.paddingOf(context).bottom, 20.0) + tabBarHeight + 28;
}
