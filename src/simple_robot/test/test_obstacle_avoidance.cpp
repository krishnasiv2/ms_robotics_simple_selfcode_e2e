#include <limits>

#include <gtest/gtest.h>
#include <sensor_msgs/msg/laser_scan.hpp>

#include "simple_robot/obstacle_avoidance.hpp"

using simple_robot::choose_motion;
using simple_robot::Motion;

sensor_msgs::msg::LaserScan scan_with(float right, float left)
{
  sensor_msgs::msg::LaserScan scan;
  scan.angle_min = -0.5;
  scan.angle_increment = 0.5;
  scan.range_min = 0.05;
  scan.range_max = 8.0;
  scan.ranges = {right, left, left};
  return scan;
}

TEST(ObstacleAvoidance, DrivesWhenClearIncludingNoReturn)
{
  EXPECT_EQ(choose_motion(scan_with(2.0, 2.0)), Motion::forward);
  const float no_return = std::numeric_limits<float>::infinity();
  EXPECT_EQ(choose_motion(scan_with(no_return, no_return)), Motion::forward);
}

TEST(ObstacleAvoidance, TurnsTowardMoreOpenSide)
{
  EXPECT_EQ(choose_motion(scan_with(0.3, 2.0)), Motion::turn_left);
  EXPECT_EQ(choose_motion(scan_with(2.0, 0.3)), Motion::turn_right);
}

TEST(ObstacleAvoidance, StopsWhenEitherSideHasNoUsableReadings)
{
  const float invalid = std::numeric_limits<float>::quiet_NaN();
  EXPECT_EQ(choose_motion(scan_with(invalid, 2.0)), Motion::stop);
  EXPECT_EQ(choose_motion(scan_with(2.0, invalid)), Motion::stop);
  EXPECT_EQ(choose_motion(sensor_msgs::msg::LaserScan{}), Motion::stop);
}
