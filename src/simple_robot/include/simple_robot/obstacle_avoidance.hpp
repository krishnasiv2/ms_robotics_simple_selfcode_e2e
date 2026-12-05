#ifndef SIMPLE_ROBOT__OBSTACLE_AVOIDANCE_HPP_
#define SIMPLE_ROBOT__OBSTACLE_AVOIDANCE_HPP_

#include <algorithm>
#include <cmath>
#include <limits>

#include <sensor_msgs/msg/laser_scan.hpp>

namespace simple_robot
{

enum class Motion { stop, forward, turn_left, turn_right };

inline Motion choose_motion(const sensor_msgs::msg::LaserScan & scan)
{
  constexpr double forward_half_angle = 0.55;
  constexpr double stop_distance = 0.65;
  double left = std::numeric_limits<double>::infinity();
  double right = std::numeric_limits<double>::infinity();
  bool left_seen = false;
  bool right_seen = false;

  for (std::size_t i = 0; i < scan.ranges.size(); ++i) {
    const double angle = scan.angle_min + i * scan.angle_increment;
    if (std::abs(angle) > forward_half_angle) {
      continue;
    }
    const double range = scan.ranges[i];
    if (std::isnan(range) || range < scan.range_min) {
      continue;
    }
    if (angle >= 0.0) {
      left = std::min(left, range);
      left_seen = true;
    } else {
      right = std::min(right, range);
      right_seen = true;
    }
  }

  if (!left_seen || !right_seen) {
    return Motion::stop;
  }
  if (std::min(left, right) < stop_distance) {
    return left >= right ? Motion::turn_left : Motion::turn_right;
  }
  return Motion::forward;
}

}  // namespace simple_robot

#endif  // SIMPLE_ROBOT__OBSTACLE_AVOIDANCE_HPP_
